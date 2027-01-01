"""Owned in-process histories follow the one-repository corral; live probes stay readonly."""
import copy
import json
from pathlib import Path

import pytest

from helpers import Project, ScriptedEngine, proposal_answer, review_answer, finding
from vitr import config, gitio, spec, steps
from vitr.canonical import canonical, read_json, write_json
from vitr.records import Store
from unittest import mock
from fakegit import _REAL, blob_id


class OwnedProject(Project):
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
def project():
    value = OwnedProject()
    yield value
    value.close()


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
    # Count non-owning records too; unrelated commits cannot evade the walk bound.
    output = 'C' + 'a' * 40 + '\0unrelated\0\nC' + 'b' * 40 + '\0unrelated\0'
    with mock.patch.object(gitio, 'HISTORY_COMMITS', 1):
        with pytest.raises(gitio.VitrError, match='commit count exceeded'):
            gitio.parse_own_commits(output, None, ('src/**',), (), ())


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
    # Exercise the production metadata parser; the corral itself models blobs in memory.
    raw = b'120000 blob ' + b'a' * 40 + b'\tspecs/link.json\0'
    with mock.patch.object(gitio, '_historical_git', return_value=raw):
        assert _REAL['historical_blob'](project.root, linked, 'specs/link.json') is None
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
    assert first['verdict'] == 'APPROVED' and [f['id'] for f in first['findings']] == ['F001']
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
    repository = project.repository
    project.write('src/app.py', repository.files(base)['src/app.py'][1].decode())
    second = project.tagged(a, 'src/other.py', 'OTHER = 8\n')
    repository.parents[second] = [base]
    project.write('src/app.py', repository.files(first)['src/app.py'][1].decode())
    merge = project.commit('Historical fixture\n\nSpec: ' + a.relative_to(project.root).as_posix()
                           + '\nSpec: ' + b.relative_to(project.root).as_posix())
    repository.parents[merge] = [first, second]
    # Wire-format data follows the production first-parent convention. No repository is created.
    tokens = []
    for at in [merge, second, first]:
        before = repository.files(repository.parents[at][0])
        after = repository.files(at)
        tokens += [('\n' if tokens else '') + 'C' + at, repository.messages[at]]
        for path in sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p)):
            old, new = before.get(path), after.get(path)
            tokens += [':' + (old[0] if old else '000000') + ' ' + (new[0] if new else '000000')
                       + ' ' + (blob_id(old[1]) if old else '0' * 40)
                       + ' ' + (blob_id(new[1]) if new else '0' * 40)
                       + ' ' + ('A' if old is None else 'D' if new is None else 'M'), path]
    output = ''.join(token + '\0' for token in tokens)
    def metadata(root, start, candidate, path, include, exclude, ignore):
        assert root == project.root and candidate == merge
        return gitio.parse_own_commits(output, path, include, exclude, ignore)
    with mock.patch.object(gitio, 'own_commits', side_effect=metadata):
        selected = project.selection(b, doc, merge)
    assert set(at for at, _ in selected['rows']) == {first, second, merge}
    assert dict(selected['rows'])[merge] == ['src/other.py']
    assert len(selected['rows']) == 3
    assert len([p for p in selected['proofs'] if p['commit'] == merge]) == 2
    assert '--diff-merges=first-parent' in gitio.SPECIFICATION_LOG
    assert not (project.root / '.git').exists()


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


def test_source_metadata_reused_by_catalog_and_owner_proofs_is_invocation_local(project):
    a, original = project.original()
    original_blob = blob_id(a.read_bytes())
    owned = project.tagged(a)
    b, successor = project.original('Successor', revise=a)
    successor_blob = blob_id(b.read_bytes())
    a.unlink()
    project.commit('Retain predecessor only in its actual immutable history')
    for index in range(12):
        project.original(f'Unrelated metadata {index}', ['src/foreign.py'])
    pin = project.tagged(b, 'src/pin.py', 'PIN = 7\n')
    expected = {
        'mode': 'lineage', 'rows': [(owned, ['src/app.py']), (pin, ['src/pin.py'])],
        'proofs': [
            {'commit': owned, 'spec_path': a.relative_to(project.root).as_posix(),
             'spec_blob': original_blob, 'spec_seal': original['seal'], 'changed_code_paths': ['src/app.py']},
            {'commit': pin, 'spec_path': b.relative_to(project.root).as_posix(),
             'spec_blob': successor_blob, 'spec_seal': successor['seal'], 'changed_code_paths': ['src/pin.py']},
        ], 'seals': sorted([original['seal'], successor['seal']]),
    }
    with mock.patch.object(gitio, 'tree_entries', wraps=gitio.tree_entries) as metadata, \
         mock.patch.object(gitio, 'historical_blob', side_effect=AssertionError('Displaced per-path metadata route')), \
         mock.patch.object(gitio, 'historical_content', wraps=gitio.historical_content) as content:
        assert project.selection(b) == expected
        first_calls = [call.args[1] for call in metadata.call_args_list]
        first_blobs = [call.args[1] for call in content.call_args_list]
        assert len(first_calls) > 10 and len(first_calls) == len(set(first_calls))
        assert len(first_blobs) == len(set(first_blobs))
        metadata.reset_mock(); content.reset_mock()
        assert project.selection(b) == expected
        assert [call.args[1] for call in metadata.call_args_list] == first_calls
        assert [call.args[1] for call in content.call_args_list] == first_blobs


@pytest.mark.parametrize('fault', ['duplicate', 'oid', 'kind', 'content'])
def test_source_metadata_failure_retains_conservative_examination(project, fault):
    a, _ = project.original()
    owned = project.tagged(a)
    original_reader = gitio.tree_entries
    def metadata(root, at, directory=None):
        entries = original_reader(root, at, directory)
        if at != owned:
            return entries
        name = a.relative_to(project.root).as_posix()
        entry = next(row for row in entries if row[3] == name)
        other = [row for row in entries if row[3] != name]
        if fault == 'duplicate': return entries + [entry]
        if fault == 'oid': return other + [(entry[0], entry[1], 'invalid', name)]
        if fault == 'kind': return other + [('160000', 'commit', entry[2], name)]
        return entries
    with mock.patch.object(gitio, 'tree_entries', side_effect=metadata):
        if fault == 'content':
            with mock.patch.object(gitio, 'historical_content', side_effect=gitio.VitrError('Historical Git command failed')):
                selected = project.selection(a)
        else:
            selected = project.selection(a)
    assert isinstance(selected.pop('bases'), list)
    assert selected == {'mode': 'conservative', 'rows': [], 'proofs': [], 'seals': [],
                        'reason': 'Historical Git command failed' if fault == 'content' else 'Invalid historical path metadata'}


@pytest.mark.parametrize('conflicting', [False, True])
def test_source_metadata_reuse_preserves_current_duplicate_and_conflict_denial(project, conflicting):
    a, original = project.original()
    project.tagged(a)
    duplicate = copy.deepcopy(original)
    if conflicting: duplicate['title'] = 'Conflicting exact seal'
    write_json(project.root / 'specs/alias.json', duplicate)
    project.commit('Current alias')
    selected = project.selection(a)
    assert isinstance(selected.pop('bases'), list)
    assert selected == {'mode': 'conservative', 'rows': [], 'proofs': [], 'seals': [],
        'reason': 'conflicting historical documents for one source seal' if conflicting else 'duplicate current source specification seal'}


def test_conservative_review_covers_the_range_from_the_declared_base(project):
    # A predecessor squashed out of history leaves its found successor's base as the boundary:
    # the review covers the paths that differ from that base, never every path of both trees.
    project.write('src/untouched.py', 'UNTOUCHED = 1\n')
    project.commit('untouched file')
    a, _ = project.original()
    project.tagged(a)
    orphan = spec.sealed({**read_json(a), 'replaces': 'f' * 64})
    write_json(a, orphan)
    project.commit('predecessor gone from history')
    selected = project.selection(a)
    assert selected['mode'] == 'conservative' and selected['bases'] == [orphan['base']]
    assembled = steps.assemble_review(project.config(), a)
    candidate = data(assembled['prompts'][0]['prompt'], 'candidate')
    assert 'src/app.py' in candidate['changed_code_paths']
    assert 'src/untouched.py' not in candidate['changed_code_paths']
    assert orphan['base'] in candidate['conservative_selection']
    assert 'no finding by itself' in candidate['conservative_selection']


def test_a_missing_predecessor_reads_only_commits_that_change_the_specification_directory(project):
    a, _ = project.original()
    code_only = [project.tagged(a, 'src/app.py', f'def add(a, b): return a + b + {n}\n') for n in range(8)]
    orphan = spec.sealed({**read_json(a), 'replaces': 'f' * 64})
    write_json(a, orphan)
    project.commit('predecessor gone from history')
    with mock.patch.object(gitio, 'tree_entries', wraps=gitio.tree_entries) as metadata:
        selected = project.selection(a)
    assert selected['mode'] == 'conservative' and selected['reason'] == 'missing source predecessor ' + 'f' * 64
    read = {call.args[1] for call in metadata.call_args_list}
    assert not read & (set(code_only[:-1]))
