"""The receiving projection retains no private journal payload or raw error."""
import json
import sqlite3
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from provider_status import Alerts, ProviderProblem, safe_projection
from capture_inbox import Inbox


def test_safe_projection_is_bounded_and_preserves_source_delivery(tmp_path):
    inbox=Inbox(tmp_path/'capture.sqlite',{'subject':'fictional'})
    alerts=Alerts(inbox)
    for i in range(3):
        alerts.report('private-operation-'+str(i),'index',ProviderProblem('private-provider',str(i),{'code':'payment_required'}))
    first=safe_projection(inbox,limit=2)
    assert len(first['items'])==2 and first['next_cursor']
    last=safe_projection(inbox,after=first['next_cursor'],limit=2)
    assert len(last['items'])==1 and last['next_cursor'] is None
    encoded=json.dumps(first)
    assert 'private-operation' not in encoded and 'private-provider' not in encoded
    assert all(row['work_preserved'] for row in first['items'])
    assert all(row['delivery']=='pending' for row in alerts.status()['alerts'])
    alerts.resolve('private-operation-0')
    assert safe_projection(inbox)['items'][0]['processing_state']=='resolved'
    with sqlite3.connect(inbox.path) as con:
        assert con.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==0


def test_existing_embedding_incidents_project_as_index_without_rewriting_journal(tmp_path):
    inbox=Inbox(tmp_path/'capture.sqlite',{'subject':'fictional'})
    alerts=Alerts(inbox)
    alerts.report('selected-index','embedding',ProviderProblem('nvidia','fixture',{'code':'quota_exhausted'}))
    projected=safe_projection(inbox)['items'][0]
    assert projected['phase']=='index' and projected['problem_code']=='quota_exhausted'
    assert alerts.status()['alerts'][0]['phase']=='embedding'


def test_every_dmk_code_projects_into_the_receiving_alerts_contract(tmp_path):
    from provider_status import ACTIONS, ALERTS_PROBLEM_CODES, alerts_problem_code
    inbox=Inbox(tmp_path/'capture.sqlite',{'subject':'fictional'})
    alerts=Alerts(inbox)
    for code in ACTIONS:
        alerts.report('operation-'+code,'selection',ProviderProblem('dmk','fixture',{'code':code}))
    items=safe_projection(inbox)['items']
    assert len(items)==len(ACTIONS)
    assert {item['problem_code'] for item in items} <= ALERTS_PROBLEM_CODES
    projected={'native_source_unselected','capture_stopped'}  # precise DMK conditions under accepted codes
    assert all(alerts_problem_code(code)==code for code in ACTIONS if code not in projected)
    for item in items:
        assert len(item['summary'])<=280 and len(item['action'])<=500


def test_unselected_native_source_keeps_its_precise_notice_under_an_accepted_code(tmp_path):
    from provider_status import ACTIONS
    inbox=Inbox(tmp_path/'capture.sqlite',{'subject':'fictional'})
    alerts=Alerts(inbox)
    alerts.report('paired','selection',ProviderProblem('dmk','paired',{'code':'native_source_unselected'}))
    alerts.report('later','index',ProviderProblem('dmk','later',{'code':'payment_required'}))
    first,later=safe_projection(inbox)['items']
    assert first['problem_code']=='observation_unreadable'
    assert first['summary']=='Memory selection pending: native source unselected.'
    assert first['action']==ACTIONS['native_source_unselected']
    # A record after it still reaches the observer.
    assert later['problem_code']=='payment_required'
    # The producer journal keeps the precise DMK code.
    assert json.loads(alerts.status()['alerts'][0]['problem_json'])['code']=='native_source_unselected'


def test_receiving_contract_code_list_matches_the_published_schema():
    """Fails if the vendored Alerts list drifts from a local Alerts checkout."""
    import pytest
    from provider_status import ALERTS_PROBLEM_CODES
    schema=Path(__file__).resolve().parents[2]/'daimon-alerts'/'schemas'/'daimon-alerts-v1.json'
    if not schema.is_file():
        pytest.skip('no local daimon-alerts checkout')
    published=json.loads(schema.read_text())['$defs']['IncidentInput']['properties']['problem_code']['enum']
    assert ALERTS_PROBLEM_CODES<=set(published)
