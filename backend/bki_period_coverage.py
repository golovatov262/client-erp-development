"""Read-only coverage of registered CRM events, separately for each bureau."""
from calendar import monthrange
from datetime import date, datetime
from zoneinfo import ZoneInfo


def summarize(rows, today=None):
    today = today or datetime.now(ZoneInfo('Europe/Moscow')).date()
    months = {}
    undated = 0
    for day, state, count in rows:
        if day is None:
            undated += count
            continue
        key = day.replace(day=1)
        bucket = months.setdefault(key, dict(new=0, waiting=0, accepted=0, rejected=0, excluded=0,superseded=0))
        bucket[state] += count
    if months:
        first, last = min(months), max(max(months), today.replace(day=1))
        while first <= last:
            months.setdefault(first, dict(new=0, waiting=0, accepted=0, rejected=0, excluded=0,superseded=0))
            first = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    result = []
    for month, counts in sorted(months.items(), reverse=True):
        end = date(month.year, month.month, monthrange(month.year, month.month)[1])
        total = sum(counts.values())
        status = ('needs_action' if counts['new'] or counts['rejected'] else
                  'waiting' if counts['waiting'] else
                  'excluded' if counts['excluded'] else
                  'accepted' if counts['accepted'] else
                  'superseded' if counts['superseded'] else 'empty')
        result.append(dict(start=month.isoformat(), end=end.isoformat(), total=total,
                           status=status, **counts))
    return dict(months=result, undated=undated)


def coverage(cur, org, bureau):
    if bureau == 'nbki':
        delivery = '''LEFT JOIN LATERAL (
            SELECT fe.delivery_status AS state FROM nbki_file_events fe
            JOIN nbki_source_files f ON f.id=fe.source_file_id
            WHERE fe.crm_event_id=e.id AND f.org_id=e.org_id AND f.archived_at IS NULL
            ORDER BY (fe.delivery_status='accepted') DESC,f.document_time DESC,f.id DESC LIMIT 1
        ) d ON TRUE'''
        active = '''EXISTS (SELECT 1 FROM nbki_exchange_packages p WHERE p.org_id=e.org_id
            AND e.id=ANY(p.event_ids)
            AND p.status IN ('queued','processing','prepared','sending','sent','delivery_unknown'))'''
    elif bureau == 'okb':
        delivery = '''LEFT JOIN LATERAL (
            SELECT pe.status AS state FROM okb_package_events pe
            JOIN okb_packages p ON p.id=pe.package_id
            WHERE pe.event_id=e.id AND p.org_id=e.org_id AND p.status NOT IN ('cancelled','failed')
            ORDER BY (pe.status='accepted') DESC,p.id DESC LIMIT 1
        ) d ON TRUE'''
        active = '''EXISTS (SELECT 1 FROM okb_package_events pe JOIN okb_packages p ON p.id=pe.package_id
            WHERE pe.event_id=e.id AND p.org_id=e.org_id
            AND p.status IN ('queued','processing','sending','sent','delivery_unknown'))'''
    else:
        raise ValueError('Неизвестное бюро')
    if __package__:from .bki_corrections import SUPERSEDED
    else:from bki_corrections import SUPERSEDED
    # Match each bureau's delivery priority; a later retry must not count twice.
    cur.execute('''SELECT (e.event_occurred_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        CASE WHEN d.state='accepted' THEN 'accepted'
             WHEN ''' + active + ''' THEN 'waiting'
             WHEN '''+SUPERSEDED+''' THEN 'superseded'
             WHEN e.status='excluded' OR l.bki_enabled IS NOT TRUE THEN 'excluded'
             WHEN d.state='rejected' THEN 'rejected'
             WHEN d.state IN ('pending','exported') THEN 'waiting'
             ELSE 'new' END AS state, count(*)
        FROM nbki_crm_events e JOIN loans l ON l.id=e.loan_id
        ''' + delivery + ''' WHERE e.org_id=%s
        GROUP BY 1,2 ORDER BY 1''', (org,))
    return summarize(cur.fetchall())
