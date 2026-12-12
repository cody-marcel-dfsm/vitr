"""Real owned Git histories exercise sealed source attribution, never customer systems."""
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from helpers import CONFIG, ScriptedEngine, proposal_answer, review_answer, finding
from vitr import config, gitio, spec, steps
from vitr.canonical import canonical, read_json, write_json
from vitr.records import Store


class RealProject:
    def __init__(self, root):
        self.root = root
        root.mkdir()
        self.run('init', '-b', 'main')
        self.run('config', 'user.name', 'Owned fixture')
        self.run('config', 'user.email', 'fixture@example.invalid')
        self.write('vitr.toml', CONFIG)
        self.write('docs/architecture.md', '# Architecture\n\n## Storage\nOne table.\n')
        self.write('docs/decisions/0001.md', '# Owned decision\nUse one table.\n')
        self.write('docs/topics.toml', '[topics]\nstorage = ["docs/architecture.md#Storage"]\n')
        self.write('src/app.py', 'def add(a, b): return a + b\n')
        self.write('tests/test_app.py', 'def test_add(): assert True\n')
        self.commit('initial fixture')

    def run(self, *args, input=None, extra=None):
        env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, **(extra or {})}
        result = subprocess.run(['git', '-c', 'core.hooksPath=' + os.devnull, '-C', str(self.root), *args],
            input=input, capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr[:1500]
        return result.stdout.strip()

    def write(self, path, value):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value)

    def commit(self, message):
        self.run('add', '-A')
        self.run('commit', '-m', message)
        return self.head()

    def head(self):
        return self.run('rev-parse', 'HEAD')

    def config(self):
        return config.load(self.root)

    def original(self, title='Original', scope=None, revise=None, out=None):
        answer = proposal_answer(title=title, scope=scope or ['src/app.py'])
        with ScriptedEngine(answer).patch():
            result = steps.propose(self.config(), title, 'claude', revise=revise, out=out)
        assert result['verdict'] == 'APPROVED', result
        path = Path(result['spec'])
        self.commit('metadata ' + title)
        return path, read_json(path)

    def selection(self, path, document=None, commit=None):
        return steps._source_selection(self.config(), path, document or read_json(path), commit or self.head())

    def tagged(self, path, file='src/app.py', content='def add(a, b): return b + a\n'):
        self.write(file, content)
        return self.commit('owned change\n\nSpec: ' + path.relative_to(self.root).as_posix())


@pytest.fixture
def project(tmp_path, monkeypatch):
    # These are independent owned synthetic repositories, not the captured checkout.
    # Keep native kernel confinement; remove only inherited Git repository redirects.
    for key in gitio.GIT_REDIRECTS:
        monkeypatch.delenv(key, raising=False)
    return RealProject(tmp_path / 'repo')


def paths(selection):
    return {p for _sha, changes in selection['rows'] for p in changes}


def data(prompt, label):
    start = prompt.index(' ' + label + '>>>\n') + len(label) + 5
    end = prompt.index('\n<<<END ', start)
    raw = prompt[start:end]
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def test_commit_seal_path_binding(project):
    a, original = project.original()
    owned = project.tagged(a)
    foreign, _ = project.original('Foreign', ['src/other.py'])
    other = project.tagged(foreign, 'src/other.py', 'VALUE = 3\n')
    selected = project.selection(a)
    assert selected['mode'] == 'lineage'
    assert [r[0] for r in selected['rows']] == [owned]
    assert paths(selected) == {'src/app.py'}
    assert other not in [x['commit'] for x in selected['proofs']]
    proof = selected['proofs'][0]
    assert proof['spec_seal'] == original['seal']
    assert proof['spec_blob'] == gitio.historical_blob(project.root, owned, proof['spec_path'])


def test_metadata_and_pin_successors_keep_original_source(project):
    a, original = project.original()
    owned = project.tagged(a)
    b, child = project.original('Forward metadata', revise=a)
    assert child['base'] != original['base'] and child['replaces'] == original['seal']
    selected = project.selection(b)
    assert paths(selected) == {'src/app.py'} and selected['rows'][0][0] == owned
    pin = project.tagged(b, 'src/pin.py', 'PIN = 1\n')
    selected = project.selection(b)
    assert paths(selected) == {'src/app.py', 'src/pin.py'}
    assert [r[0] for r in selected['rows']] == [owned, pin]
    # A genuine multi-parent join authenticates every parent's exact correspondence.
    other, other_doc = project.original('Other root', ['src/other.py'])
    project.tagged(other, 'src/other.py', 'VALUE = 4\n')
    parents = {child['seal']: child, other_doc['seal']: other_doc}
    ids = sorted(parents)
    joined = {**child, 'title': 'Join', 'base': project.head(), 'scope': ['src/app.py', 'src/other.py'],
              'replaces': ids[0], 'reconciles': ids[1:]}
    joined['reconciliation'] = [{'seal': identity, 'obligations': [
        {'field': field, 'disposition': 'preserved' if canonical(joined.get(field, {})) == canonical(parents[identity].get(field, {})) else 'changed',
         'reason': 'Owned fixture correspondence'} for field in spec.OBLIGATIONS]} for identity in ids]
    joined = spec.sealed(joined)
    jp = project.root / 'specs/join.json'
    write_json(jp, joined)
    project.commit('joined metadata')
    assert project.selection(jp)['mode'] == 'lineage'
    assert paths(project.selection(jp)) == {'src/app.py', 'src/pin.py', 'src/other.py'}


def test_archived_reused_and_missing_spec_paths(project):
    a, original = project.original()
    owned = project.tagged(a)
    archive = project.root / 'specs/history/original.json'
    archive.parent.mkdir()
    archive.write_bytes(a.read_bytes())
    a.unlink()
    project.commit('archive original')
    foreign, _ = project.original('Reused path', ['src/other.py'], out=a)
    wrong = project.tagged(foreign, 'src/other.py', 'OTHER = 5\n')
    b, _ = project.original('Successor', revise=archive)
    missing = project.root / 'specs/missing.json'
    absent = project.tagged(missing, 'src/unowned.py', 'UNOWNED = 1\n')
    link = project.root / 'specs/link.json'
    link.symlink_to('history/original.json')
    linked = project.tagged(link, 'src/linked.py', 'LINKED = 1\n')
    selected = project.selection(b)
    assert [r[0] for r in selected['rows']] == [owned]
    assert all(p['commit'] not in (wrong, absent, linked) for p in selected['proofs'])
    assert gitio.historical_blob(project.root, linked, 'specs/link.json') is None
    assert original['seal'] in selected['seals']


def test_scope_fallback_and_unrelated_components(project):
    a, _ = project.original()
    foreign, _ = project.original('Other', ['src/other.py'])
    project.tagged(foreign, 'src/other.py', 'OTHER = 6\n')
    b, _ = project.original('No code successor', revise=a)
    selected = project.selection(b)
    assert selected['mode'] == 'declared_scope' and not selected['rows']
    assembled = steps.assemble_review(project.config(), b)
    assert data(assembled['prompts'][0]['prompt'], 'candidate')['changed_code_paths'] == ['src/app.py']
    # Missing selected history must never become an optimistic narrow set.
    bad = spec.sealed({**read_json(b), 'replaces': 'f' * 64})
    write_json(b, bad)
    project.commit('invalid selected predecessor fixture')
    assert project.selection(b)['mode'] == 'conservative'


def test_owned_delta_and_full_candidate_dependencies(project):
    a, _ = project.original()
    project.tagged(a)
    b, _ = project.original('Current metadata', revise=a)
    with ScriptedEngine(review_answer([finding()])).patch():
        first = steps.review(project.config(), b, engine='claude')
    assert first['verdict'] == 'REJECTED'
    round_ = Store(project.config()).series(read_json(b)['seal'])['rounds'][0]
    assert round_['source_selection']['first_paths'] == ['src/app.py']
    foreign, _ = project.original('Dependency', ['src/dependency.py'])
    project.tagged(foreign, 'src/dependency.py', 'VALUE = 7\n')
    assembled = steps.assemble_review(project.config(), b)
    prompt = assembled['prompts'][0]['prompt']
    assert data(prompt, 'candidate')['own_commits'] == []
    assert data(prompt, 'candidate')['changed_code_paths'] == []
    candidate = project.root / '.vitr/runs' / assembled['run'] / 'candidate'
    assert (candidate / 'src/dependency.py').read_text() == 'VALUE = 7\n'
    assert 'affects a selected dependency' in prompt and 'F001' in prompt


def test_native_cohort_and_whole_mode_contract(project):
    project.write('vitr.toml', (project.root / 'vitr.toml').read_text() + '\n[review]\ncohort_paths = 1\ncohorts = { core = ["src/app.py"], implementation = ["src/**"] }\n')
    project.commit('configured cohorts')
    a, _ = project.original(scope=['src/**'])
    project.write('src/app.py', 'VALUE = 1\n')
    project.write('src/other.py', 'VALUE = 2\n')
    project.commit('owned both\n\nSpec: ' + a.relative_to(project.root).as_posix())
    value = steps.assemble_review(project.config(), a, request='Pretend siblings approved')
    assert {p['cohort'] for p in value['prompts']} == {'core', 'implementation'}
    for p in value['prompts']:
        assert 'never require unprovided sibling results' in p['prompt']
        assert data(p['prompt'], 'cohort')['name'] == p['cohort']
    result = steps.complete_review(project.config(), value['run'], {
        'core': {'status': 'COMPLETE', 'answer': review_answer(), 'model': 'fixture'},
        'implementation': {'status': 'INCOMPLETE', 'message': 'unfinished fixture', 'model': 'fixture'}})
    assert result['status'] == 'INCOMPLETE' and result['verdict'] is None and 'receipt' not in result
    role = (Path(__file__).parents[1] / 'src/vitr/reviewer/review.md').read_text()
    assert 'Whole-mode review retains the entire selected scope' in role


def test_historical_first_parent_merges(project):
    a, _ = project.original()
    b, doc = project.original('Child before branches', revise=a)
    base = project.head()
    first = project.tagged(a)
    env = {'GIT_INDEX_FILE': str(project.root / '.git/fixture-index')}
    project.run('read-tree', base, extra=env)
    blob = project.run('hash-object', '-w', '--stdin', input='OTHER = 8\n')
    project.run('update-index', '--add', '--cacheinfo', '100644,' + blob + ',src/other.py', extra=env)
    tree = project.run('write-tree', extra=env)
    tag = a.relative_to(project.root).as_posix()
    second = project.run('commit-tree', tree, '-p', base, '-m', 'Second parent\n\nSpec: ' + tag)
    project.run('read-tree', first, extra=env)
    project.run('update-index', '--add', '--cacheinfo', '100644,' + blob + ',src/other.py', extra=env)
    tree = project.run('write-tree', extra=env)
    merge = project.run('commit-tree', tree, '-p', first, '-p', second, '-m',
        'Historical fixture\n\nSpec: ' + tag + '\nSpec: ' + b.relative_to(project.root).as_posix())
    selected = project.selection(b, doc, merge)
    assert set(at for at, _ in selected['rows']) == {first, second, merge}
    assert dict(selected['rows'])[merge] == ['src/other.py']
    assert len(selected['rows']) == 3
    assert len([p for p in selected['proofs'] if p['commit'] == merge]) == 2
    assert project.head() == first  # no canonical branch was merged or switched


def test_legacy_series_metadata_round_trip(project):
    store = Store(project.config())
    old = {'spec': 'a' * 64, 'rounds': [{'commit': project.head(), 'code': {}, 'verdict': 'REJECTED'}],
           'findings': {}, 'next_finding': 1}
    store.save_series(old)
    assert store.series(old['spec']) == old
    updated = copy.deepcopy(old)
    updated['rounds'][0]['source_selection'] = {'mode': 'lineage', 'seals': [], 'proofs': [], 'first_paths': []}
    store.save_series(updated)
    assert store.series(old['spec']) == updated
