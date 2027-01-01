"""Discover actual stale accounts without redoing valid consolidation passes."""
import json

import pytest

from tests.test_durable_memory_foundation import mc  # noqa: F401


def account(memory,title,source):
    row=memory._read_chapter(source)
    return memory.add_text('library',title,'An attributed derived account.',metadata={
        'mode':'inferred','evidence':[f"mem:{row['record_uid']}@{row['revision']}"]})


def test_reconciliation_follows_current_dependencies_and_stops_after_commit(mc):  # noqa: F811
    from consolidationctl import reconciliation_plan,preview,apply
    original=mc.add_text('episodes','Trial','The human reported a successful replay.')
    first=account(mc,'Project',original)
    second=account(mc,'Lesson',first)
    assert reconciliation_plan(mc)['state']=='idle'
    mc.update_chapter(original,content='The human corrected the report: some readings were lost.')
    plan=reconciliation_plan(mc,limit=1)
    assert plan['ready'][0]['chapter_id']==first
    assert plan['blocked'][0]['chapter_id']==second
    assert plan['ready_count']==plan['blocked_count']==1
    # Repeating discovery is read-only; no artificial second queue or revision.
    assert plan==reconciliation_plan(mc,limit=1)
    assert mc._read_chapter(first)['revision']==1
    for sequence,target,support in [(1,first,original),(2,second,first)]:
        hint=reconciliation_plan(mc)['ready'][0]
        assert hint['chapter_id']==target
        decision=dict(outcome='applied',reason='Preserve the later correction.',records=[dict(
            scope=dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account'),key='account',operation='update',chapter_id=target,expected_revision=hint['expected_revision'],
            title=mc._read_chapter(target)['title'],raw='The human corrected the replay report: some readings were lost.',
            engram_type='semantic')])
        apply(preview([support],mc,profile='native'),decision,memory=mc,
              supports_by_record={'account':[support]},stream_id='fixture:reconciliation',
              sequence=sequence,event_id=str(sequence),selection_version='fixture')
    assert reconciliation_plan(mc)['state']=='idle'
    assert mc.history(first)[0]['raw']=='An attributed derived account.'


def test_missing_cyclic_and_protected_support_remain_pending_without_starving_ready(mc):  # noqa: F811
    from consolidationctl import reconciliation_plan
    original=mc.add_text('episodes','Lost original','An original report.')
    missing=account(mc,'Missing evidence',original)
    mc.delete_chapter(original)
    cycle=mc.add_text('library','Cycle','Legacy cyclic account.')
    row=mc._read_chapter(cycle)
    mc.update_chapter(cycle,metadata={'mode':'inferred','evidence':[f"mem:{row['record_uid']}@2"]})
    external=mc.add_text('library','File source','Maintained by a separate source owner.',source_kind='file')
    protected=account(mc,'File-derived',external)
    mc.update_chapter(external,content='Changed externally owned source.')
    ordinary=mc.add_text('episodes','Independent','A separate original.')
    ready=account(mc,'Ready after blocked accounts',ordinary)
    # An observed/native report is not an inferred account to rewrite.
    observed=account(mc,'Observed report',ordinary)
    mc.update_chapter(observed,metadata={'mode':'reported'})
    mc.update_chapter(ordinary,content='A separate corrected original.')
    plan=reconciliation_plan(mc,limit=1)
    assert plan['ready_count']==1 and plan['blocked_count']==3
    assert plan['ready'][0]['chapter_id']==ready
    assert plan['blocked'][0]['chapter_id']==missing
    whole=reconciliation_plan(mc,limit=10)
    blocked={r['chapter_id']:r for r in whole['blocked']}
    assert blocked[cycle]['blockers'][0]['status']=='cyclic'
    assert blocked[protected]['blockers'][0]['reason']=='protected_support'
    assert observed not in [r['chapter_id'] for r in whole['ready']+whole['blocked']]
    assert 'raw' not in json.dumps(whole)


@pytest.mark.parametrize('now, same', [
    (dict(event_ts=5), True), (dict(location=dict(place='Ada\'s town')), True), (dict(importance=0.9, tags=['x']), True),
    (dict(metadata={'mode': 'reported', 'evidence': ['event-time:by its events'], 'date_precision': 'day'}), True),
    (dict(content='Ada waited in the rain.'), False), (dict(title='Another'), False), (dict(summary='Ada did not wait.'), False),
    (dict(actor='Bea'), False), (dict(engram_type='semantic'), False), (dict(metadata={'mode': 'inferred'}), False),
    (dict(metadata={'mode': 'reported', 'correction_of': 'another'}), False)])
def test_a_source_that_still_says_the_same_leaves_its_accounts_as_they_are(mc, now, same):
    """It asks no model: the worker rewrites only what the plan names."""
    from consolidationctl import reconciliation_plan
    first = mc.add_text('episodes', 'The wait', 'Ada waited.', metadata={'mode': 'reported'})
    uid = mc.expand(first)['record_uid']
    account = mc.add_text('library', 'How Ada waits', 'Ada waits.', metadata={'mode': 'inferred', 'evidence': [f'mem:{uid}@1']})
    mc.update_chapter(first, **now)
    assert mc.expand(first)['revision'] == 2
    assert (mc.expand(account)['support_status'], reconciliation_plan(mc)['ready_count']) == (('current', 0) if same else ('needs_reconciliation', 1))


@pytest.mark.parametrize('field, was, now', [('event_ts', 5, 9), ('event_ts', 5, None),
                                            ('location', dict(place='North'), dict(place='South'))])
def test_another_date_or_place_is_another_thing_said(mc, field, was, now):
    from consolidationctl import reconciliation_plan
    first = mc.add_text('episodes', 'The wait', 'Ada waited.')
    mc.update_chapter(first, **{field: was})
    uid = mc.expand(first)['record_uid']
    mc.add_text('library', 'How Ada waits', 'Ada waits.', metadata={'mode': 'inferred', 'evidence': [f'mem:{uid}@2']})
    assert reconciliation_plan(mc)['state'] == 'idle'
    mc.update_chapter(first, **{field: now})
    assert reconciliation_plan(mc)['ready_count'] == 1


def test_a_source_that_went_back_or_lost_its_history_is_changed(mc):
    from support_currency import check
    first = mc.add_text('episodes', 'The wait', 'Ada waited.')
    uid = mc.expand(first)['record_uid']
    mc.update_chapter(first, event_ts=5)
    with mc.connect() as con:
        assert [one['status'] for one in check(con, [(uid, 1), (uid, 2), (uid, 3)])] == ['current', 'current', 'changed']
        con.execute('DELETE FROM chapter_revisions')
        assert check(con, [(uid, 1)])[0]['status'] == 'changed'
