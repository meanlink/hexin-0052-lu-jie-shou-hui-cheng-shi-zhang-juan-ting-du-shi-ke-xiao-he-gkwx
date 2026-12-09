from core.errors import DomainError
from core.jobs import enqueue
from domain.exhibit import scroll


def find(conn,key,*,lock=False):
    query="SELECT * FROM guide_cards WHERE id=%s"+(" FOR UPDATE" if lock else "")
    row=conn.execute(query,(key,)).fetchone()
    if row is None:
        raise DomainError(404,"Walkthrough card was not found")
    return row


def _job(conn, job_id):
    if job_id is None:
        return None
    return conn.execute(
        "SELECT id, kind, status, result, error, created_at, completed_at "
        "FROM jobs WHERE id=%s",
        (job_id,),
    ).fetchone()


def create(conn, code, budget, actor, *, idempotency_key=None):
    scroll(conn,code)
    # 同一幂等键的重复申请直接返回原卡与原任务：不新增卡片版本、不重复算卡。
    if idempotency_key is not None:
        existing=conn.execute(
            "SELECT * FROM guide_cards WHERE idempotency_key=%s",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            return {
                "card_id": existing["id"], "job": _job(conn, existing["job_id"]),
                "idempotent": True, "state": existing["state"],
            }
    row=conn.execute(
        "INSERT INTO guide_cards(scroll_code,max_run_ms,author,idempotency_key) "
        "VALUES (%s,%s,%s,%s) RETURNING id",
        (code,budget,actor,idempotency_key),
    ).fetchone()
    job=enqueue(conn,"scroll-walkthrough",{"card_id":row["id"]})
    conn.execute("UPDATE guide_cards SET job_id=%s WHERE id=%s",(job["id"],row["id"]))
    return {"card_id":row["id"],"job":job,"idempotent":False}


def retry(conn,key,actor):
    """对同一张卡重新入队一次计算（用于中断后的重跑）。

    只允许仍在排队或被暂扣的卡重试；ready/witnessed 的时刻表是已定版本，
    永不重算。worker 端的 plan 对已落表结果幂等回读，不会新增停读点。
    """
    card=find(conn,key,lock=True)
    if card["state"] not in ("queued","held"):
        raise DomainError(409,"Card timetable is finalized; the original version is preserved")
    job=enqueue(conn,"scroll-walkthrough",{"card_id":key,"retry":True})
    conn.execute("UPDATE guide_cards SET job_id=%s WHERE id=%s",(job["id"],key))
    return {"card_id":key,"job":job,"retried":True,"state":card["state"]}


def list_for_scroll(conn,code):
    scroll(conn,code)
    return conn.execute(
        "SELECT c.*, "
        "  (SELECT count(*) FROM guide_stops g WHERE g.card_id=c.id) AS stop_count "
        "FROM guide_cards c WHERE c.scroll_code=%s ORDER BY c.id",
        (code,),
    ).fetchall()
