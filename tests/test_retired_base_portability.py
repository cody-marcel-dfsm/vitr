"""Fresh-line availability preserves authenticated historical obligations, never active authority."""
import copy
import json
from pathlib import Path
from unittest import mock

import pytest
from helpers import ScriptedEngine, proposal_answer, review_answer
from test_lineage_reconciliation import project, original, fork, answer_for
from test_check_metadata import no_execution
from vitr import cli, gitio, mcp, spec, steps
from vitr.canonical import read_json, write_json


def retain(project, commits):
    """An in-process fresh fetch sees only the replayed line; no extra repository exists."""
    repository = project.repository
    repository.order[:] = commits
    repository.commits = {sha: repository.commits[sha] for sha in commits}
    repository.parents = {sha: commits[index - 1:index] for index, sha in enumerate(commits)}


def portable_chain(project, *, same_path=False):
    published = project.head()
    project.write('docs/old.md', 'Old unpublished context')
    project.commit('old comparison base')
    first = original(project, 'First')
    project.commit('original approved obligation')
    middle = original(project, 'Middle', first)
    project.commit('intermediate approved obligation')
    before = {path: path.read_bytes() for path in (first, middle)}
    output = middle if same_path else project.root / 'specs/portable.json'
    with ScriptedEngine(proposal_answer(title='Ignored rewrite')).patch():
        result = steps.propose(project.config(), 'Review exact obligations against published ancestor.',
            'claude', revise=middle, base=published, base_only=True, out=output)
    assert result['verdict'] == 'APPROVED', result
    current = Path(result['spec'])
    old, new = json.loads(before[middle]), read_json(current)
    for key in old.keys() - {'base', 'replaces', 'stamp', 'findings', 'seal'}:
        assert new[key] == old[key]
    assert new['base'] == published and new['replaces'] == old['seal']
    assert first.read_bytes() == before[first]
    if not same_path:
        assert middle.read_bytes() == before[middle]
    project.write('src/app.py', 'def add(a, b):\n    return b + a\n')
    candidate = project.commit('replayed integrated candidate\n\nSpec: ' + current.relative_to(project.root).as_posix())
    if same_path:
        # The predecessor JSON survives on current-line ancestry, its source base does not.
        prior = project.repository.order[-2]
        retain(project, [published, prior, candidate])
    else:
        retain(project, [published, candidate])
    return published, current, before


def test_native_base_only_successor_survives_fresh_availability_and_binds_new_review(project):
    published, current, before = portable_chain(project)
    retired = [json.loads(data) for data in before.values()]
    missing = {document['base'] for document in retired}
    assert all(not gitio.exists(project.root, base) for base in missing)
    exists = gitio.exists
    def active_only(root, base):
        assert base not in missing, 'retired base must never be resolved'
        return exists(root, base)
    executed = []
    with mock.patch.object(gitio, 'exists', side_effect=active_only), \
            mock.patch('vitr.extensions.runner', return_value=lambda config, target:
                       executed.append(target) or {'outcome': 'passed'}):
        result = steps.check(project.config(), published, 'build')
    assert result['verdict'] == 'APPROVED', result
    assert executed == ['tests/test_app.py']
    assert all(entry['test'] is None for entry in result['specs'] if 'replaced_by' in entry)
    records = list((project.config().state / 'tests').glob('*.json'))
    assert len(records) == 1 and records[0].name.startswith(read_json(current)['seal'])
    with ScriptedEngine(review_answer()).patch():
        reviewed = steps.review(project.config(), current, engine='claude')
    assert reviewed['verdict'] == 'APPROVED', reviewed
    assert reviewed['spec'] == read_json(current)['seal']
    receipt = read_json(Path(reviewed['receipt']))
    assert receipt['spec'] == read_json(current)['seal']
    assert receipt['commit'] == project.head()
    assert not any(document['seal'] == receipt['spec'] for document in retired)
    assert all(path.read_bytes() == data for path, data in before.items())


def test_missing_retired_bases_metadata_cli_mcp_parity_has_no_execution(project, capsys):
    published, current, _ = portable_chain(project)
    with no_execution():
        result = steps.check(project.config(), published, 'build', metadata_only=True)
        assert cli.main(['-C', str(project.root), 'check', '--base', published,
                         '--context', 'build', '--metadata-only']) == 0
        printed = json.loads(capsys.readouterr().out)
        remote = mcp.call(project.root, 'check', {'base': published, 'context': 'build', 'metadata_only': True})
    assert result == printed == remote
    assert result['valid'] and result['verdict'] is None and not result['tests_executed']
    assert len([e for e in result['specs'] if e['role'] == 'retired']) == 2
    assert all(e['base_is_ancestor'] is False for e in result['specs'] if e['role'] == 'retired')
    assert next(e for e in result['specs'] if e['role'] == 'active')['spec_base'] == published


def test_missing_same_path_historical_base_retains_actual_committed_identity(project):
    published, _, _ = portable_chain(project, same_path=True)
    result = steps.check(project.config(), published, 'build', metadata_only=True)
    assert result['valid'], result
    historical = [e for e in result['specs'] if 'historical_commit' in e]
    assert len(historical) == 1 and historical[0]['role'] == 'retired'
    assert historical[0]['base_is_ancestor'] is False


def test_missing_active_base_is_reported_and_its_component_still_runs(project):
    """Corrals (owner direction, Cody, 2026-12-14): a squashed-away base is noted; the range runs."""
    base = project.head()
    bad = original(project, 'Missing active')
    document = read_json(bad)
    write_json(bad, spec.sealed({**document, 'base': 'f' * 40}))
    independent = original(project, 'Independent')
    project.commit('missing active base and independent component')
    ran = []
    with mock.patch('vitr.extensions.runner', return_value=lambda c, t: ran.append(t) or {'outcome': 'passed'}):
        result = steps.check(project.config(), base, 'build')
    assert result['verdict'] == 'APPROVED' and ran
    missing = next(e for e in result['specs'] if e['seal'] == read_json(bad)['seal'])
    assert missing['test'] == 'APPROVED' and missing['notes'] == ['base ' + 'f' * 40 + ' is not in this repository']
    assert next(e for e in result['specs'] if e['seal'] == read_json(independent)['seal'])['test'] == 'APPROVED'


@pytest.mark.parametrize('operation', ['verify', 'test', 'review', 'base-only'])
def test_standalone_and_base_only_admission_remain_strict(project, operation):
    _, _, before = portable_chain(project)
    path = next(iter(before))
    engine = ScriptedEngine()
    with engine.patch(), mock.patch('vitr.extensions.runner', side_effect=AssertionError('no runner')):
        if operation == 'verify': result = steps.verify(project.config(), path)
        elif operation == 'test': result = steps.test(project.config(), path)
        elif operation == 'review': result = steps.review(project.config(), path, engine='claude')
        else: result = steps.propose(project.config(), 'No unknown original admission.', 'claude',
            revise=path, base=project.repository.order[0], base_only=True)
    assert result.get('verdict') != 'APPROVED' and 'not in this repository' in str(result)
    assert not engine.requests


def test_reconciliation_full_closure_stays_strict_for_retired_missing_base(project):
    published = project.head()
    project.write('docs/old.md', 'Original context')
    old = project.commit('old unpublished base')
    root, branches = fork(project)
    # Each active input has a valid current base; only its retired predecessor is unavailable.
    with mock.patch.object(gitio, 'exists', side_effect=lambda r, b: b != old):
        engine = ScriptedEngine(answer_for(branches))
        with engine.patch():
            result = steps.propose(project.config(), 'Strict full closure.', 'claude',
                reconcile=branches, base=published)
    assert result['status'] == 'ERROR' and not engine.requests
    assert 'Invalid reconciliation ancestry' in result['message'] and old in result['message']


@pytest.mark.parametrize('damage', ['seal', 'base-shape', 'coverage', 'classification', 'unknown-parent', 'duplicate'])
def test_retired_history_tolerance_never_authenticates_corrupt_components(project, damage):
    published, current, before = portable_chain(project)
    paths = [*before, current]
    documents = {p.relative_to(project.root).as_posix(): read_json(p) for p in paths}
    first = next(iter(documents))
    document = documents[first]
    if damage == 'seal': document['title'] = 'Unauthenticated'
    else:
        if damage == 'base-shape': document['base'] = 'bad'
        elif damage == 'coverage': document['tests'][0]['covers'] = []
        elif damage == 'classification': document['classifications']['protected_effects'] = ['unknown']
        elif damage == 'unknown-parent': document['replaces'] = '0' * 64
        elif damage == 'duplicate': documents['specs/duplicate.json'] = copy.deepcopy(document)
        if damage != 'duplicate':
            changed_seals = {}
            for path, item in documents.items():
                old_seal = item['seal']
                if item.get('replaces') in changed_seals:
                    item['replaces'] = changed_seals[item['replaces']]
                documents[path] = spec.sealed(item)
                changed_seals[old_seal] = documents[path]['seal']
    result = spec.replacement_entries(documents, {}, list(documents), project.config(),
        allow_missing_retired_bases=True)
    assert all(e['problems'] and 'replaced_by' not in e and e['test'] is None for e in result)


def test_unresolved_fork_and_cycle_never_gain_retired_status(project):
    _, branches = fork(project)
    docs = {p.relative_to(project.root).as_posix(): read_json(p) for p in (project.root / 'specs').glob('*.json')}
    entries = spec.replacement_entries(docs, {}, list(docs), project.config(), allow_missing_retired_bases=True)
    assert all(e['problems'] and 'replaced_by' not in e for e in entries)
    docs = {'specs/a.json': {'seal': 'a'*64, 'replaces': 'b'*64},
            'specs/b.json': {'seal': 'b'*64, 'replaces': 'a'*64}}
    # Cryptographic fixed-point cycles are infeasible; exercise the graph primitive separately.
    with mock.patch.object(spec, 'verify', return_value=[]), \
            mock.patch.object(gitio, 'exists', side_effect=AssertionError('invalid graph grants no availability phase')):
        entries = spec.replacement_entries(docs, {}, list(docs), project.config(), allow_missing_retired_bases=True)
    assert all('cycle' in str(e['problems']) and 'replaced_by' not in e for e in entries)
