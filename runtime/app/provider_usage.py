"""Summarize reported usage without treating unknown provider use as zero."""

_HOSTED = """
    SELECT CASE WHEN a.input_overflow IS TRUE THEN NULL
                ELSE coalesce(a.observed_input_tokens,m.input_tokens) END AS input_tokens,
           CASE WHEN a.output_overflow IS TRUE THEN NULL
                ELSE coalesce(a.observed_output_tokens,m.output_tokens) END AS output_tokens
    FROM runtime.hosted_model_attempts m
    LEFT JOIN runtime.hosted_budget_anomalies a ON a.attempt_id=m.id
    WHERE m.run_id=$1 AND m.provider_id IS NOT NULL
"""
_BYOK = """
    SELECT input_tokens,output_tokens FROM runtime.byok_model_attempts
    WHERE run_id=$1 AND outcome<>'not_dispatched'
"""


def _dimension(total, reported, known_tokens, *, completed):
    if total == 0 and completed:
        return {"status": "reported", "known_tokens": 0}
    if not reported:
        return {"status": "unknown", "known_tokens": None}
    return {"status": "reported" if reported == total else "partial", "known_tokens": int(known_tokens)}


async def provider_usage_summary(conn, run_id, mode, *, completed):
    ledger = _BYOK if mode == "byok" else _HOSTED
    usage = await conn.fetchrow(
        f"""SELECT count(*) AS attempts,
                   count(input_tokens) AS inputs_reported, sum(input_tokens) AS input_sum,
                   count(output_tokens) AS outputs_reported, sum(output_tokens) AS output_sum
            FROM ({ledger}) AS attempts""",
        run_id,
    )
    return {
        "input": _dimension(usage["attempts"], usage["inputs_reported"], usage["input_sum"], completed=completed),
        "output": _dimension(usage["attempts"], usage["outputs_reported"], usage["output_sum"], completed=completed),
    }
