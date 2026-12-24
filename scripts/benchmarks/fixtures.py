"""Disposable MySQL fixture for the loopback-only Compose experiment."""

import secrets
from concurrent.futures import ThreadPoolExecutor

import httpx

from .load import AGENTS, REQUESTERS

SIZES = {"standard": (100_000, 200), "large": (1_000_000, 10_000)}


def sql(compose, stmt):
    return compose(
        "exec",
        "-T",
        "db",
        "sh",
        "-ec",
        'MYSQL_PWD="$MYSQL_PASSWORD" mysql -umigrator --default-character-set=utf8mb4 --batch --skip-column-names helpdesk',
        stdin=stmt,
        timeout=900,
    )


def seed(compose, scale):
    """Batch inserts run off the clock. Never accept a database URL."""
    if (
        sql(
            compose,
            "SELECT (SELECT count(*) FROM users)+(SELECT count(*) FROM tickets)+(SELECT count(*) FROM documents);",
        )
        != "0"
    ):
        raise RuntimeError("Refusing to seed a nonempty database")
    pw = secrets.token_urlsafe(32)
    compose(
        "exec",
        "-T",
        "api",
        "python",
        "-m",
        "helpdesk.accounts",
        "create",
        "bench-seed",
        "--team",
        "control",
        "--role",
        "requester",
        "--password-stdin",
        stdin=pw + "\n",
    )

    def rebuild(module):
        compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "migrate",
            "python",
            "-m",
            module,
            "--rebuild-offline",
            timeout=900,
        )

    populate(lambda statement: sql(compose, statement), scale, rebuild)
    return pw


def populate(run, scale, rebuild):
    """Same generated statements for Compose and the disposable integration database."""
    size, manuals = SIZES[scale]
    steps = range(0, size, 25_000)
    batch = []
    for lo in steps:
        high = lo + 25_000
        batch.append(f"""
        INSERT INTO tickets(id,team_id,requester_id,assignee_id,title,description,status,version,created_at)
        SELECT CONCAT('old',LPAD(n,8,'0')),CONCAT('t',n%2),CONCAT('r',LPAD(n%2000,5,'0')),
            IF((n DIV 2000)%10=0,NULL,CONCAT('a',LPAD(n%8,2,'0'))),
            CONCAT('设备 A',100+(n%100),' 故障处理 ',n),
            CONCAT('操作时设备连接中断，请排查网络线路和适配器。现场编号 ',n,'，历史问题 E',1000+(n%100),'。'),
            CASE (n DIV 2000)%10 WHEN 0 THEN 'open' WHEN 1 THEN 'in_progress' ELSE 'resolved' END,
            LEAST(3,1+((n DIV 2000)%10)),DATE_FORMAT(DATE_ADD('2023-01-01 00:00:00',INTERVAL n MINUTE),'%Y-%m-%dT%H:%i:%s+00:00')
        FROM fixture_range WHERE n>={lo} AND n<{high};
        INSERT INTO ticket_events(ticket_id,version,kind,actor_id,actor,note,created_at)
        SELECT id,1,'created',requester_id,requester_id,'',created_at FROM tickets
        WHERE id>='old{lo:08d}' AND id<'old{high:08d}';
        INSERT INTO ticket_events(ticket_id,version,kind,actor_id,actor,note,created_at)
        SELECT id,2,'claimed',assignee_id,assignee_id,'',created_at FROM tickets
        WHERE id>='old{lo:08d}' AND id<'old{high:08d}' AND version>=2;
        INSERT INTO ticket_events(ticket_id,version,kind,actor_id,actor,note,created_at)
        SELECT id,3,'resolved',assignee_id,assignee_id,'调整交换机端口后恢复。',created_at FROM tickets
        WHERE id>='old{lo:08d}' AND id<'old{high:08d}' AND version>=3;
        """)
    run(
        f"""
        CREATE TABLE fixture_digit(n INT NOT NULL PRIMARY KEY);
        INSERT INTO fixture_digit VALUES (0),(1),(2),(3),(4),(5),(6),(7),(8),(9);
        CREATE TABLE fixture_range(n INT NOT NULL PRIMARY KEY);
        INSERT INTO fixture_range SELECT a.n+10*b.n+100*c.n+1000*d.n+10000*e.n+100000*f.n
        FROM fixture_digit a CROSS JOIN fixture_digit b CROSS JOIN fixture_digit c
        CROSS JOIN fixture_digit d CROSS JOIN fixture_digit e CROSS JOIN fixture_digit f
        WHERE f.n < {size // 100000};
        SET @ph=(SELECT password_hash FROM users WHERE username='bench-seed');
        INSERT INTO users(id,username,team_id,role,password_hash)
        SELECT CONCAT('r',LPAD(n,5,'0')),CONCAT('r',LPAD(n,5,'0')),CONCAT('t',n%2),'requester',@ph
        FROM fixture_range WHERE n<2000;
        INSERT INTO users(id,username,team_id,role,password_hash)
        SELECT CONCAT('a',LPAD(n,2,'0')),CONCAT('a',LPAD(n,2,'0')),CONCAT('t',n%2),'agent',@ph
        FROM fixture_range WHERE n<8;
        INSERT INTO document_heads(id,team_id,latest_submitted)
        SELECT CONCAT('guide',LPAD(n,5,'0')),CONCAT('t',n%2),1 FROM fixture_range WHERE n<{manuals};
        INSERT INTO documents(id,team_id,version,is_current,title,text)
        SELECT CONCAT('guide',LPAD(n,5,'0')),CONCAT('t',n%2),1,1,CONCAT('A',100+n,' 维护步骤'),
        CONCAT('设备 A',100+n,' 出现 E',1000+n,' 时检查连接、供电和指示灯，保留故障时间与设备编号。',
        REPEAT('现场应先记录灯态和报修位置，确认线路是否松动。若其他设备也中断，告知值班人员，等待网络恢复。请在工单中写明现象和处理过程。',8))
        FROM fixture_range WHERE n<{manuals};
        {"".join(batch)}
        DROP TABLE fixture_range,fixture_digit;
        ANALYZE TABLE tickets,documents;
    """,
    )
    # This is a bulk import before the first application write. Use the same
    # offline backfill as operators after a data import. Old builds have none.
    if run("SHOW TABLES LIKE 'ticket_counts';"):
        rebuild("helpdesk.queue_counts")
    if run("SHOW TABLES LIKE 'manual_postings';"):
        rebuild("helpdesk.manual_index")
    counts = run(
        "SELECT (SELECT count(*) FROM tickets),(SELECT count(*) FROM ticket_events),(SELECT count(*) FROM documents WHERE is_current=1);",
    )
    if tuple(map(int, counts.split())) != (size, size * 27 // 10, manuals):
        raise RuntimeError("Unexpected fixture size")


def login(base, pw):
    with httpx.Client(base_url=base, timeout=30, trust_env=False) as http:

        def one(name):
            res = http.post("/auth/login", json={"username": name, "password": pw})
            res.raise_for_status()
            return res.json()["access_token"]

        with ThreadPoolExecutor(max_workers=3) as workers:
            names = REQUESTERS + AGENTS
            return dict(zip(names, workers.map(one, names), strict=True))


def verify_summary(compose, base, tokens):
    verify_counts(lambda statement: sql(compose, statement), base, tokens)


def verify_counts(run, base, tokens):
    """Check against live groupings, independently of all API-side optimizations."""
    with httpx.Client(base_url=base, trust_env=False, timeout=35) as http:
        for name in ("a00", "a01", "r00000", "r00001"):
            team = "t" + str(int(name[1:]) % 2)
            own = "" if name in AGENTS else f" AND requester_id='{name}'"
            truth = run(
                f"""SELECT SUM(status='open'),SUM(status='in_progress'),
            SUM(status='resolved'),SUM(status='in_progress' AND COALESCE(assignee_id,'')='{name}')
            FROM tickets WHERE team_id='{team}' {own};""",
            )
            expected = dict(
                zip(
                    ["open", "in_progress", "resolved", "mine"],
                    map(int, truth.split()),
                    strict=True,
                )
            )
            res = http.get(
                "/api/tickets/summary",
                headers={"Authorization": "Bearer " + tokens[name]},
            )
            if res.status_code != 200 or res.json() != expected:
                raise RuntimeError("API summary differs from independent SQL counts")


def audit(compose):
    return audit_writes(lambda statement: sql(compose, statement))


def audit_writes(run):
    """Compare new work only. Include unlinked rows when an individual request failed."""
    raw = run(
        """
        SELECT COUNT(*),COUNT(DISTINCT t.source_draft_id),
        COALESCE(SUM(t.status='resolved' AND t.version=3),0),
        (SELECT COUNT(*) FROM drafts WHERE status='confirmed'),
        (SELECT COUNT(*) FROM receipts),
        (SELECT COUNT(*) FROM ticket_events e WHERE e.ticket_id NOT LIKE 'old%')
        FROM tickets t WHERE t.id NOT LIKE 'old%';
        SELECT count(*) FROM tickets t LEFT JOIN drafts d ON d.id=t.source_draft_id
        LEFT JOIN receipts r ON r.ticket_id=t.id AND r.user_id=t.requester_id
        WHERE t.id NOT LIKE 'old%' AND (d.ticket_id IS NULL OR t.id<>d.ticket_id OR r.user_id IS NULL);
        SELECT count(*) FROM (SELECT t.id,GROUP_CONCAT(e.kind ORDER BY e.version) kinds
        FROM tickets t LEFT JOIN ticket_events e ON e.ticket_id=t.id
        WHERE t.id NOT LIKE 'old%' GROUP BY t.id HAVING kinds IS NULL OR kinds<>'created,claimed,resolved') q;
    """,
    )
    names = [
        "tickets",
        "sources",
        "resolved",
        "confirmed",
        "receipts",
        "events",
        "broken_links",
        "incomplete_histories",
    ]
    return dict(zip(names, map(int, raw.split()), strict=True))


def draft_snapshot(compose, *, legacy):
    """All drafts in this stack are new. The baseline predates draft_receipts."""
    total, editable = map(
        int,
        sql(
            compose, "SELECT COUNT(*),COALESCE(SUM(status='editable'),0) FROM drafts;"
        ).split(),
    )
    links = None
    if not legacy:
        rows = sql(
            compose,
            """
            SELECT r.`key`,d.id FROM draft_receipts r LEFT JOIN drafts d
            ON d.id=r.draft_id AND d.owner_id=r.user_id AND d.team_id=r.team_id
            AND r.saved_version=1 ORDER BY r.`key`;
        """,
        )
        links = [line.split() for line in rows.splitlines()]
        if any(did == "NULL" for _, did in links):
            raise ValueError("Unlinked manual save receipt")
    return {"drafts": total, "editable": editable, "links": links}
