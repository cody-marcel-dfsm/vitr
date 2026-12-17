"""Native prompt assembly keeps review subjects distinct on identical code."""
import json
import re
from pathlib import Path

import pytest

from helpers import Project, ScriptedEngine, finding, proposal_answer, review_answer
from vitr import steps
from vitr.canonical import read_json
from vitr.errors import EngineTimeout
from vitr.records import Store


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def propose(project, title, revise=None):
    with ScriptedEngine(proposal_answer(title=title)).patch():
        result = steps.propose(project.config(), title, 'claude', revise=revise)
    assert result['verdict'] == 'APPROVED'
    project.commit('metadata ' + title)
    return Path(result['spec'])


def review(project, path, answer, request=''):
    engine = ScriptedEngine(answer)
    with engine.patch():
        result = steps.review(project.config(), path, request=request, engine='claude')
    assert len(engine.requests) == 1
    return result, engine.requests[0].prompt


def section(prompt, name):
    value = re.search(r'<<<DATA \S+ ' + re.escape(name) + r'>>>\n(.*?)\n<<<END', prompt, re.S)
    assert value is not None, name
    return json.loads(value.group(1))


def test_distinct_specs_on_identical_code_keep_their_subjects(project):
    selected = propose(project, 'Selected service')
    foreign = propose(project, 'Sibling component')
    first, _ = review(project, foreign, EngineTimeout('SIBLING_UNREAD_METHOD_872'))
    stored = Store(project.config()).run_dir(first['run']) / 'run.json'
    original = stored.read_bytes()
    current, prompt = review(project, selected, review_answer())
    history = section(prompt, 'prior review observations')
    assert history['earlier attempts at this request'] == history['selected_lineage_other_requests'] == []
    sibling, = history['other_subjects_same_code']
    assert sibling['run'] == first['run'] and sibling['spec'] == read_json(foreign)['seal']
    assert sibling['spec'] != history['selected_subject']['spec']
    assert sibling['code_sha256'] == current['code_sha256'] and sibling['same_code']
    assert sibling['request_sha256'] != current['request_sha256']
    assert 'missing' not in sibling and 'message' not in sibling
    assert 'SIBLING_UNREAD_METHOD_872' not in prompt
    assert stored.read_bytes() == original
    assert current['verdict'] == 'APPROVED' and 'repeat' not in current


def test_changed_request_and_directed_parent_remain_selected_context(project):
    parent = propose(project, 'Original subject')
    first, _ = review(project, parent, EngineTimeout('SELECTED_PENDING_284'), 'First question')
    child = propose(project, 'Revised subject', revise=parent)
    second, prompt = review(project, child, review_answer(), 'New question')
    history = section(prompt, 'prior review observations')
    assert history['earlier attempts at this request'] == []
    prior, = history['selected_lineage_other_requests']
    assert prior['run'] == first['run'] and prior['spec'] == read_json(parent)['seal']
    assert read_json(parent)['seal'] in history['selected_subject']['lineage_seals']
    assert 'SELECTED_PENDING_284' in json.dumps(prior)
    assert 'repeat' not in second
    third, prompt = review(project, child, review_answer(), 'New question')
    history = section(prompt, 'prior review observations')
    exact, = history['earlier attempts at this request']
    assert exact['run'] == second['run']
    assert exact['request_sha256'] == third['request_sha256']
    assert third['repeat']['earlier'] == [second['run']]
    assert third['verdict'] == 'APPROVED'


def test_shared_findings_and_unknown_provenance_remain_context(project):
    project.write('src/shared.py', 'VALUE = 7\n')
    project.write('src/unrelated.py', 'OTHER = 9\n')
    project.write('src/app.py', 'from shared import VALUE\ndef add(a, b): return a + b\n')
    project.commit('shared dependency and unrelated component')
    selected = propose(project, 'Selected entry point')
    sibling = propose(project, 'Other entry point')
    shared = finding('low', paths=('src/shared.py',))
    shared['reproduction'] = 'Selected and sibling entry points consume shared VALUE.'
    unrelated = finding('low', paths=('src/unrelated.py',))
    unrelated['reproduction'] = 'A separate component has an independent problem.'
    previous, _ = review(project, sibling, review_answer([shared, unrelated]))
    store = Store(project.config())
    unknown = {'run': '20000101T000000Z-unknown', 'step': 'review', 'status': 'INCOMPLETE',
               'code_sha256': previous['code_sha256'], 'request_sha256': 'legacy',
               'message': 'UNKNOWN_UNREAD_METHOD_913', 'findings': [shared]}
    store.save_run(unknown)
    before = {r['run']: (store.run_dir(r['run']) / 'run.json').read_bytes() for r in store.runs('review')}
    own, _ = review(project, selected, review_answer([finding('low')]), 'Selected concern')
    assembled = steps.assemble_review(project.config(), selected, request='Follow-up selected concern')
    prompt = assembled['prompts'][0]['prompt']
    history = section(prompt, 'prior review observations')
    context, = history['other_subjects_same_code']
    assert context['run'] == previous['run'] and context['findings'] == previous['findings']
    assert {tuple(f['affected_paths']) for f in context['findings']} == {('src/shared.py',), ('src/unrelated.py',)}
    legacy, = history['unknown_subject']
    assert legacy['spec'] is None and legacy['findings'] == [shared]
    assert 'UNKNOWN_UNREAD_METHOD_913' not in prompt
    assert section(prompt, 'open findings')[0]['found_in'] == own['run']
    assert (store.run_dir(assembled['run']) / 'candidate' / 'src/shared.py').read_text() == 'VALUE = 7\n'
    for run, content in before.items():
        assert (store.run_dir(run) / 'run.json').read_bytes() == content


def test_selected_assessment_context_survives_normalization_and_lineage(project):
    parent = propose(project, 'Original assessment')
    answer = review_answer()
    answer.update(status='INCOMPLETE', missing='Remaining dependency failure paths',
                  summary='Inspected entry construction; authority checks remain')
    first, _ = review(project, parent, answer, 'Initial assessment')
    assert first['missing'] is None and first['coverage_gap'] == answer['missing']
    store = Store(project.config())
    stored = store.run_dir(first['run']) / 'run.json'
    original = stored.read_bytes()

    # The fresh engine fails: prior approval and observations supply no replacement answer.
    failed, prompt = review(project, parent, EngineTimeout('Fresh engine did not answer'),
                            'Initial assessment')
    prior, = section(prompt, 'prior review observations')['earlier attempts at this request']
    assert prior['summary'] == answer['summary']
    assert prior['coverage_gap'] == answer['missing']
    assert prior['missing'] is None and prior['same_code']
    assert failed['status'] == 'INCOMPLETE' and failed['verdict'] is None
    assert 'receipt' not in failed

    child = propose(project, 'Successor assessment', revise=parent)
    _, prompt = review(project, child, review_answer(), 'Assess remaining dependency paths')
    history = section(prompt, 'prior review observations')
    prior = next(r for r in history['selected_lineage_other_requests'] if r['run'] == first['run'])
    assert prior['summary'] == answer['summary'] and prior['coverage_gap'] == answer['missing']
    assert prior['spec'] == read_json(parent)['seal']
    assert stored.read_bytes() == original


def test_unrelated_and_unknown_assessment_text_never_becomes_selected_coverage(project):
    selected = propose(project, 'Selected assessment')
    foreign = propose(project, 'Foreign assessment')
    answer = review_answer()
    answer.update(summary='FOREIGN_COVERAGE_189', status='INCOMPLETE', missing='FOREIGN_GAP_189')
    previous, _ = review(project, foreign, answer)
    store = Store(project.config())
    store.save_run({'run': '20000101T000000Z-unknown', 'step': 'review', 'status': 'COMPLETE',
                    'code_sha256': previous['code_sha256'], 'request_sha256': 'legacy',
                    'summary': 'UNKNOWN_COVERAGE_189', 'coverage_gap': 'UNKNOWN_GAP_189',
                    'findings': []})
    _, prompt = review(project, selected, review_answer())
    history = section(prompt, 'prior review observations')
    for group in ('other_subjects_same_code', 'unknown_subject'):
        prior, = history[group]
        assert not {'summary', 'coverage_gap', 'missing', 'message'} & prior.keys()
    for marker in ('FOREIGN_COVERAGE_189', 'FOREIGN_GAP_189', 'UNKNOWN_COVERAGE_189', 'UNKNOWN_GAP_189'):
        assert marker not in prompt


def test_legacy_selected_record_has_no_invented_assessment(project):
    selected = propose(project, 'Legacy assessment')
    first, _ = review(project, selected, review_answer())
    store = Store(project.config())
    record = read_json(store.run_dir(first['run']) / 'run.json')
    record.pop('summary', None)
    record.pop('coverage_gap', None)
    store.save_run(record)
    original = (store.run_dir(first['run']) / 'run.json').read_bytes()
    _, prompt = review(project, selected, review_answer())
    prior, = section(prompt, 'prior review observations')['earlier attempts at this request']
    assert prior['summary'] is None and prior['coverage_gap'] is None
    assert (store.run_dir(first['run']) / 'run.json').read_bytes() == original


def test_delta_and_live_authority_keep_fresh_inputs_and_open_findings(project):
    selected = propose(project, 'Delta assessment')
    first_answer = review_answer([finding('high')])
    first_answer['summary'] = 'Prior inspection under the original storage authority'
    first, _ = review(project, selected, first_answer)
    project.write('docs/architecture.md', '# Architecture\n\n## Storage\n\nCURRENT_AUTHORITY_512\n')
    project.write('docs/reviewer.md', 'CURRENT_REVIEWER_CONFIGURATION_512\n')
    project.write('vitr.toml', (project.root / 'vitr.toml').read_text()
                  + '\n[reviewer]\ninstructions = "docs/reviewer.md"\n')
    project.commit('live authority amendment')
    current_answer = review_answer([finding('high', id='F001')], presence='yes')
    current_answer['summary'] = 'Fresh current-authority assessment'
    current, prompt = review(project, selected, current_answer)
    prior, = section(prompt, 'prior review observations')['earlier attempts at this request']
    assert prior['summary'] == first_answer['summary'] and prior['same_code']
    assert 'CURRENT_AUTHORITY_512' in prompt
    assert 'CURRENT_REVIEWER_CONFIGURATION_512' in prompt
    assert current['request_sha256'] == first['request_sha256']
    assert section(prompt, 'candidate')['changed_code_paths'] == []
    assert section(prompt, 'open findings')[0]['id'] == 'F001'
    assert current['summary'] == current_answer['summary']

    project.write('src/app.py', 'def add(a, b):\n    return b + a\n')
    project.commit('implementation delta')
    changed, prompt = review(project, selected, review_answer())
    assert changed['code_sha256'] != current['code_sha256']
    assert section(prompt, 'candidate')['changed_code_paths'] == ['src/app.py']
    assert re.search(r'<<<DATA \S+ prior review observations>>>', prompt) is None
    assert section(prompt, 'open findings')[0]['id'] == 'F001'
    assert 'CURRENT_AUTHORITY_512' in prompt
    assert 'CURRENT_REVIEWER_CONFIGURATION_512' in prompt


def test_review_instruction_separates_reports_from_verified_current_coverage():
    from vitr import __version__
    text = (Path(__file__).resolve().parents[1] / 'src/vitr/reviewer/review.md').read_text()
    assert 'attributed historical reports, not verified coverage or a reused answer' in text
    assert 'live authorities and reviewer configuration' in text
    assert 'Separate verified unchanged observations from remaining assessment' in text
    assert 'Issue a fresh independent decision' in text
    assert tuple(map(int, __version__.split('.'))) >= (0, 0, 18)
    assert 'First examine the specification, candidate/cohort assignment, native test evidence' in text
    assert 'Merely observing unfinished work is not a substitute for assessing it' in text
    assert 'coverage of an unread required input' in text
    assert 'report precise verified progress and remaining gaps' in text
