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
