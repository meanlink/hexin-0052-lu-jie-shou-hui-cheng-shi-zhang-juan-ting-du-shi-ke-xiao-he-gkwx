from domain import cards, exhibit, practice, spline, timing

# 换正常彩排场次复核时允许的最大核对 MAE（毫秒）。
# 超过该误差（或算卡过程中断）时卡片暂扣（state='held'），不得见证/签发。
VERIFY_MAE_LIMIT_MS = 500
HOLD_REASON_MAE = "verification_mae_exceeded"
HOLD_REASON_INTERRUPTED = "calculation_interrupted"


def _stop_marks(conn, key):
    return [
        row["mark"]
        for row in conn.execute(
            "SELECT mark FROM guide_stops WHERE card_id=%s ORDER BY ordinal", (key,)
        ).fetchall()
    ]


def _replay_result(row, stops):
    """重复执行同一卡时回读已落表的版本，不做任何写入。"""
    return {
        "card_id": row["id"],
        "state": row["state"],
        "total_ms": row["total_ms"],
        "archive_rows": None,
        "holdout_mae_ms": row["check_mae_ms"],
        "check_mae_ms": row["check_mae_ms"],
        "verify_limit_ms": VERIFY_MAE_LIMIT_MS,
        "hold_reason": row["hold_reason"],
        "stops": stops,
        "idempotent_replay": True,
    }


def _prune(picked, budget):
    """在 max_run_ms 内裁剪可选标记。

    超窗时每次裁掉估算停留最短（慢读价值最低）的可选标记；被十段慢读抬高的
    街角车摊 CART 这类高价值可选景标会优先保留。mandatory 门标/尾章永不裁。
    移动耗时按相邻标记每毫米 3ms 计，中间标记不改变总移动时长。
    """
    picked = list(picked)
    while True:
        _, elapsed = timing.stops(*zip(*picked, strict=True))
        if elapsed <= budget:
            return picked, elapsed
        removable = [item for item in picked if not item[0]["mandatory"]]
        if not removable:
            return picked, elapsed
        victim = min(removable, key=lambda item: item[1])
        picked.remove(victim)


def plan(conn, key):
    row = cards.find(conn, key, lock=True)

    # 重复执行纪律：卡片已算完（ready/held/witnessed）时直接回读原时刻表，
    # 不新增停读点、不另建卡版本。
    if row["state"] in ("ready", "held", "witnessed"):
        return _replay_result(row, _stop_marks(conn, key))
    if row["state"] == "blocked":
        return {
            "card_id": key, "state": "blocked",
            "reason": row["blocker"] or "calculation_blocked",
            "idempotent_replay": True,
        }

    code = row["scroll_code"]
    budget = row["max_run_ms"]
    length = exhibit.scroll(conn, code)["length_mm"]
    archive = practice.eligible(conn, code, length)
    marks = exhibit.marks(conn, code)
    if not archive or not any(mark["mandatory"] for mark in marks):
        conn.execute("UPDATE guide_cards SET state='blocked',blocker='incomplete_scroll_coverage' WHERE id=%s", (key,))
        return {"card_id": key, "state": "blocked", "reason": "incomplete_scroll_coverage"}

    # 防御性重入：queued 卡若已有停读点，只回读既有版本，避免重复插入。
    if conn.execute("SELECT 1 FROM guide_stops WHERE card_id=%s LIMIT 1", (key,)).fetchone():
        return _replay_result(row, _stop_marks(conn, key))

    scores, mae = spline.fit(archive, marks, length)
    picked = list(zip(marks, scores, strict=True))
    picked, elapsed = _prune(picked, budget)

    if elapsed > budget:
        conn.execute(
            "UPDATE guide_cards SET state='blocked',blocker='mandatory_stops_exceed_budget',total_ms=%s WHERE id=%s",
            (elapsed, key),
        )
        return {"card_id": key, "state": "blocked", "minimum_ms": elapsed,
                "reason": "mandatory_stops_exceed_budget"}

    parts, elapsed = timing.stops(*zip(*picked, strict=True))
    for number, (mark, arrival, dwell) in enumerate(parts, 1):
        conn.execute(
            "INSERT INTO guide_stops(card_id,scroll_code,mark,ordinal,dwell_ms,arrival_ms) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (key, code, mark["mark"], number, dwell, arrival),
        )

    stop_marks = [mark["mark"] for mark, _, _ in parts]
    mae_value = round(float(mae), 3)

    # 质量门槛：以正常彩排留出组的核对 MAE 为准；超过 500ms 即暂扣。
    # 时刻表（含街角车摊停读点）已原样落表并可对账，但卡片不进入 ready，
    # 主管无法对暂扣卡提交见证或签认。
    if mae_value > VERIFY_MAE_LIMIT_MS:
        conn.execute(
            "UPDATE guide_cards SET state='held',total_ms=%s,check_mae_ms=%s,checked_at=now(),"
            "hold_reason=%s,calc_version=1 WHERE id=%s",
            (elapsed, mae_value, HOLD_REASON_MAE, key),
        )
        return {
            "card_id": key, "state": "held", "total_ms": elapsed,
            "archive_rows": len(archive), "holdout_mae_ms": mae_value,
            "check_mae_ms": mae_value, "verify_limit_ms": VERIFY_MAE_LIMIT_MS,
            "hold_reason": HOLD_REASON_MAE, "stops": stop_marks,
        }

    conn.execute(
        "UPDATE guide_cards SET state='ready',total_ms=%s,check_mae_ms=%s,checked_at=now(),"
        "hold_reason=NULL,calc_version=1 WHERE id=%s",
        (elapsed, mae_value, key),
    )
    return {
        "card_id": key, "state": "ready", "total_ms": elapsed,
        "archive_rows": len(archive), "holdout_mae_ms": mae_value,
        "check_mae_ms": mae_value, "verify_limit_ms": VERIFY_MAE_LIMIT_MS,
        "hold_reason": None, "stops": stop_marks,
    }
