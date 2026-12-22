"""Turn stored poll logs into the numbers the README reports.

Conditional GET saves bytes and parsing. It does not reduce the number of
requests: both arms send one request per feed per round. So nothing here
reports "request savings".
"""


def _ratio(numerator, denominator):
    # Rounded so the same input always gives the same JSON text.
    return None if not denominator else round(numerator / denominator, 4)


def _bytes(con, table, skip_round=None):
    where = "" if skip_round is None else f"WHERE round <> {int(skip_round)}"
    return con.execute(f"SELECT COALESCE(SUM(bytes_downloaded), 0) FROM {table} {where}").fetchone()[0]


def measure_savings(con):
    """Compare the conditional arm with the naive arm over the same feeds and rounds."""
    first_round = con.execute("SELECT MIN(round) FROM poll_log").fetchone()[0]
    requests, with_validator, not_modified, failed, rechecked_304 = con.execute("""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE sent_etag IS NOT NULL OR sent_last_modified IS NOT NULL),
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED'),
               COUNT(*) FILTER (WHERE outcome = 'FETCH_FAILED'),
               -- a 304 whose stored payload was parsed again for a due date recheck
               COUNT(*) FILTER (WHERE outcome = 'NOT_MODIFIED' AND rechecked)
        FROM poll_log
    """).fetchone()
    naive_requests = con.execute("SELECT COUNT(*) FROM naive_poll_log").fetchone()[0]

    cond_all, naive_all = _bytes(con, "poll_log"), _bytes(con, "naive_poll_log")
    cond_later, naive_later = _bytes(con, "poll_log", first_round), _bytes(con, "naive_poll_log", first_round)

    feeds_without_validators = con.execute("""
        SELECT COUNT(*) FROM (
            SELECT feed_id FROM poll_log WHERE outcome = 'OK'
            GROUP BY feed_id
            HAVING COUNT(*) FILTER (WHERE got_etag IS NOT NULL OR got_last_modified IS NOT NULL) = 0
        )
    """).fetchone()[0]
    same_body = con.execute("SELECT COUNT(*) FROM poll_log WHERE same_body").fetchone()[0]

    return {
        "requests_conditional": requests,
        "requests_naive": naive_requests,
        "requests_with_validator": with_validator,
        "not_modified_304": not_modified,
        "fetch_failed": failed,
        "hit_rate_of_requests_with_validator": _ratio(not_modified, with_validator),
        "hit_rate_of_all_requests": _ratio(not_modified, requests),
        "parses_skipped": not_modified - rechecked_304,
        "bytes_conditional": cond_all,
        "bytes_naive": naive_all,
        "bytes_saved_share": _ratio(naive_all - cond_all, naive_all),
        "bytes_conditional_after_first_round": cond_later,
        "bytes_naive_after_first_round": naive_later,
        "bytes_saved_share_after_first_round": _ratio(naive_later - cond_later, naive_later),
        "feeds_sending_no_validators": feeds_without_validators,
        "same_body_200_despite_validator": same_body,
        "bytes_note": "response body bytes on the wire, before decompression; headers excluded",
    }
