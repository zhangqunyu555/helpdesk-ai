import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  Check,
  CheckCircle2,
  CircleDashed,
  ClipboardList,
  Clock3,
  FilePlus2,
  History,
  Inbox,
  RefreshCw,
  RotateCcw,
  Search,
  UserCheck,
  ArrowRight,
  X,
} from "lucide-react";
import { api, ApiError, jsonBody, type Session, type Ticket } from "./api";
import { Badge, Empty, ErrorBox } from "./ui";

type EventKind = "created" | "claimed" | "resolved" | "released" | "reopened";
type Timeline = {
  ticket: Ticket;
  events: {
    kind: EventKind;
    version: number;
    actor: string;
    actor_id: string;
    created_at: string;
    note: string;
    request_id: string | null;
  }[];
};
type Filter = "all" | "mine" | Ticket["status"];
type Counts = Record<Exclude<Filter, "all">, number>;
type Page = { items: Ticket[]; next_cursor: string | null };
const verbs: Record<EventKind, string> = {
  created: "提交报修",
  claimed: "接手工单",
  resolved: "标记为已解决",
  released: "退回队列",
  reopened: "重新打开工单",
};
const filters = [
  { id: "all", name: "全部工单", Icon: ClipboardList },
  { id: "open", name: "待处理", Icon: Inbox },
  { id: "in_progress", name: "处理中", Icon: Clock3 },
  { id: "resolved", name: "已解决", Icon: CheckCircle2 },
  { id: "mine", name: "我负责的", Icon: UserCheck },
] as const;

function date(iso: string) {
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return "时间未知";
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}
const code = (ticket: Ticket) => "#" + ticket.id.slice(0, 8).toUpperCase();

export function TicketDesk({
  session,
  initial,
  onOpened,
  onNew,
}: {
  session: Session;
  initial: string;
  onOpened: () => void;
  onNew: () => void;
}) {
  const token = session.access_token,
    agent = session.user.role === "agent";
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState(initial);
  const [showDetail, setShowDetail] = useState(Boolean(initial));
  const [counts, setCounts] = useState<Counts>();
  const [page, setPage] = useState<Page>({ items: [], next_cursor: null });
  const [cursor, setCursor] = useState<string | null>(null);
  const [pending, setPending] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [edited, setEdited] = useState(false);
  const searchBox = useRef<HTMLInputElement>(null);
  const selectedId = selected || page.items[0]?.id;
  function allowDiscard() {
    return !edited || window.confirm("处理说明尚未提交，确认放弃本次编辑吗？");
  }
  function refresh(message = "") {
    setCursor(null);
    setNotice(message);
    setRevision((n) => n + 1);
  }
  function choose(value: Filter) {
    if (saving || !allowDiscard()) return;
    setFilter(value);
    setCursor(null);
    setSelected("");
    setShowDetail(false);
    setEdited(false);
    setNotice("");
  }
  function select(id: string) {
    if (saving || (selectedId !== id && !allowDiscard())) return;
    setSelected(id);
    setShowDetail(true);
    setNotice("");
    if (selectedId !== id) setEdited(false);
    if (window.matchMedia("(max-width: 800px)").matches)
      window.scrollTo({ top: 0 });
  }
  useEffect(() => {
    if (initial) onOpened();
  }, [initial, onOpened]);
  useEffect(() => {
    const handle = setTimeout(() => {
      const clean = search.trim().replace(/^#/, "");
      if (term === clean) return;
      setCursor(null);
      setTerm(clean);
      setSelected("");
      setShowDetail(false);
      setNotice("");
      setEdited(false);
    }, 230);
    return () => clearTimeout(handle);
  }, [search, term]);

  useEffect(() => {
    const ac = new AbortController();
    const params = new URLSearchParams({ limit: "20" });
    if (term) params.set("q", term);
    if (filter === "mine") params.set("mine", "true");
    else if (filter !== "all") params.set("status", filter);
    if (cursor) params.set("cursor", cursor);
    setPending(true);
    setError("");
    Promise.all([
      api<Page>("/api/tickets?" + params, token, { signal: ac.signal }),
      api<Counts>("/api/tickets/summary", token, { signal: ac.signal }),
    ])
      .then(([list, summary]) => {
        if (ac.signal.aborted) return;
        setCounts(summary);
        setPage((old) => ({
          items: cursor
            ? [
                ...new Map(
                  [...old.items, ...list.items].map((t) => [t.id, t]),
                ).values(),
              ]
            : list.items,
          next_cursor: list.next_cursor,
        }));
        if (!cursor)
          setSelected((old) =>
            list.items.some((x) => x.id === old)
              ? old
              : list.items[0]?.id || "",
          );
      })
      .catch((e) => {
        if (!ac.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!ac.signal.aborted) setPending(false);
      });
    return () => ac.abort();
  }, [filter, term, cursor, revision, token]);
  const current = page.items.find((t) => t.id === selectedId);
  const totals = counts && {
    ...counts,
    all: counts.open + counts.in_progress + counts.resolved,
  };
  return (
    <div
      className={"ticket-desk " + (showDetail && current ? "detail-mode" : "")}
    >
      <div className="stat-strip" aria-label="工单状态筛选">
        {filters
          .filter((f) => agent || f.id !== "mine")
          .map(({ id, name, Icon }) => (
            <button
              className={"stat " + id}
              key={id}
              aria-pressed={filter === id}
              disabled={saving}
              onClick={() => choose(id)}
            >
              <span className="stat-label">
                <Icon size={17} />
                {name}
              </span>
              <b>{totals?.[id] ?? "–"}</b>
            </button>
          ))}
      </div>
      <div className="queue-toolbar">
        <div className="icon-input">
          <Search size={17} />
          <input
            aria-label="搜索工单"
            disabled={saving || edited}
            type="search"
            ref={searchBox}
            placeholder={
              edited ? "请先提交或清空处理说明" : "搜索编号、标题或故障详情"
            }
            value={search}
            maxLength={100}
            onChange={(e) => setSearch(e.target.value)}
          />
          {search && !edited && (
            <button
              className="icon-button"
              aria-label="清空搜索"
              onClick={() => {
                setSearch("");
                searchBox.current?.focus();
              }}
            >
              <X size={15} />
            </button>
          )}
        </div>
        <button
          className="secondary reload"
          aria-label="刷新工单"
          title="刷新工单"
          disabled={pending || saving}
          onClick={() => {
            if (allowDiscard()) {
              setEdited(false);
              refresh();
            }
          }}
        >
          <RefreshCw size={16} className={pending ? "spin" : ""} />
          <span>刷新</span>
        </button>
        <button
          className="primary queue-new"
          aria-label="发起新报修"
          onClick={onNew}
        >
          <FilePlus2 size={16} />
          新建报修
        </button>
      </div>
      <ErrorBox error={error} />
      {notice && (
        <div
          role="status"
          className={
            "alert " + (notice.includes("已更新") ? "warning" : "success")
          }
        >
          {notice}
        </div>
      )}
      {!pending && page.items.length === 0 ? (
        <section className="card">
          <Empty>
            {term
              ? "没有匹配的工单"
              : filter !== "all"
                ? "此队列暂无工单"
                : "暂无工单"}
          </Empty>
          <div className="empty-action">
            {term || filter !== "all" ? (
              <button
                className="secondary"
                onClick={() => {
                  setSearch("");
                  choose("all");
                }}
              >
                清空筛选
              </button>
            ) : (
              <button className="link-button" onClick={onNew}>
                提交第一份报修
                <ArrowRight size={16} />
              </button>
            )}
          </div>
        </section>
      ) : (
        <div className="queue-grid">
          <section
            className="ticket-list card"
            aria-busy={pending}
            aria-label="工单列表"
          >
            <div className="list-head">
              <h2>{filters.find((x) => x.id === filter)?.name}</h2>
              <small>{pending ? "正在读取…" : "按创建时间倒序"}</small>
            </div>
            {page.items.map((t) => (
              <button
                key={t.id}
                className="ticket-row"
                aria-pressed={t.id === selectedId}
                disabled={saving || pending}
                onClick={() => select(t.id)}
              >
                <div className="row-label">
                  <span className="number">{code(t)}</span>
                  <Badge status={t.status} />
                </div>
                <strong>{t.title}</strong>
                <div className="list-meta">
                  <span>
                    {t.assignee_id === session.user.id &&
                    t.status === "in_progress"
                      ? "我负责 · "
                      : ""}
                    {date(t.created_at)}
                  </span>
                  <ArrowUpRight size={15} />
                </div>
              </button>
            ))}
            {page.next_cursor && (
              <button
                disabled={pending}
                className="load-more"
                onClick={() => setCursor(page.next_cursor)}
              >
                加载更多
              </button>
            )}
          </section>
          {current && (
            <TicketDetail
              key={current.id + ":" + revision}
              item={current}
              session={session}
              onSaving={setSaving}
              onEdit={setEdited}
              onChange={(message) => {
                setEdited(false);
                refresh(message);
              }}
              onBack={() => setShowDetail(false)}
            />
          )}
        </div>
      )}
    </div>
  );
}

type DetailProps = {
  item: Ticket;
  session: Session;
  onBack: () => void;
  onChange: (message: string) => void;
  onSaving: (value: boolean) => void;
  onEdit: (value: boolean) => void;
};
function TicketDetail({
  item,
  session,
  onBack,
  onChange,
  onSaving,
  onEdit,
}: DetailProps) {
  const [data, setData] = useState<Timeline | null>(null);
  const [note, setNote] = useState("");
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const posting = useRef(false);
  const path = "/tickets/" + encodeURIComponent(item.id);
  useEffect(() => {
    const ac = new AbortController();
    setError("");
    setData(null);
    api<Timeline>(path + "/timeline", session.access_token, {
      signal: ac.signal,
    })
      .then((v) => {
        if (!ac.signal.aborted) setData(v);
      })
      .catch((e) => {
        if (!ac.signal.aborted) setError(e.message);
      });
    return () => ac.abort();
  }, [path, session.access_token, retry]);
  const ticket = data?.ticket ?? item;
  const user = session.user;
  const assigned = ticket.assignee_id === user.id;
  const agent = user.role === "agent";
  const canClaim = agent && !ticket.assignee_id && ticket.status !== "resolved";
  const canHandle = agent && assigned && ticket.status === "in_progress";
  const canReopen =
    user.id === ticket.requester_id && ticket.status === "resolved";
  const handler = data?.events.find((e) => e.actor_id === ticket.assignee_id);
  async function transition(status: Ticket["status"]) {
    if (!data || posting.current) return;
    posting.current = true;
    setBusy(true);
    onSaving(true);
    setError("");
    try {
      await api<Ticket>(path, session.access_token, {
        method: "PATCH",
        body: jsonBody({
          status,
          expected_version: ticket.version,
          note: note.trim(),
        }),
      });
      onChange(
        code(ticket) +
          " " +
          (status === "in_progress"
            ? "已由你接手"
            : status === "resolved"
              ? "已解决"
              : canReopen
                ? "已重新打开"
                : "已退回待处理队列"),
      );
    } catch (e) {
      if (e instanceof ApiError && [403, 409].includes(e.status)) {
        onChange(
          "工单已更新，请重新核对当前状态。" +
            (note.trim() ? "未提交的说明：" + note.trim() : ""),
        );
      } else
        setError(
          "未确认操作结果，请先刷新工单核对。" +
            (e instanceof Error ? e.message : ""),
        );
    } finally {
      posting.current = false;
      setBusy(false);
      onSaving(false);
    }
  }
  return (
    <article
      className="card ticket-detail"
      aria-label="工单详情"
      data-unsaved={!!note}
      data-saving={busy}
    >
      <button className="link-button mobile-back" onClick={onBack}>
        <ArrowLeft size={16} />
        返回列表
      </button>
      <div className="row-label">
        <span className="number">
          {code(ticket)} · v{ticket.version}
        </span>
        <Badge status={ticket.status} />
      </div>
      <h2>{ticket.title}</h2>
      <div className="ticket-meta">
        <span>
          报修人{" "}
          <strong>
            {ticket.requester_id === user.id
              ? "我"
              : data?.events.find((e) => e.kind === "created")?.actor ||
                "历史记录"}
          </strong>
        </span>
        <span>
          处理人{" "}
          <strong>
            {assigned
              ? "我"
              : handler?.actor || (ticket.assignee_id ? "已分配" : "待接手")}
          </strong>
        </span>
        <span>{date(ticket.created_at)}</span>
      </div>
      <p className="description preserve-space">{ticket.description}</p>
      <ErrorBox error={error} />
      {!data ? (
        error ? (
          <button className="secondary" onClick={() => setRetry((n) => n + 1)}>
            重新读取
          </button>
        ) : (
          <p role="status">正在载入处理记录…</p>
        )
      ) : (
        <>
          {canClaim && (
            <div className="claim-action">
              <span>
                <CircleDashed size={17} />
                等待处理人接手
              </span>
              <button
                className="primary"
                disabled={busy}
                onClick={() => void transition("in_progress")}
              >
                <UserCheck size={17} />
                接手工单
              </button>
            </div>
          )}
          {(canHandle || canReopen) && (
            <div className="handle-ticket">
              <label>
                {canReopen ? "补充说明" : "处理说明"}
                <textarea
                  maxLength={1200}
                  rows={3}
                  value={note}
                  disabled={busy}
                  placeholder={
                    canReopen
                      ? "请补充仍未解决的现象…"
                      : "说明处理过程、结果或退回原因，报修人可见。"
                  }
                  onChange={(e) => {
                    setNote(e.target.value);
                    onEdit(!!e.target.value);
                  }}
                />
              </label>
              <div className="button-row">
                {canHandle ? (
                  <>
                    <button
                      className="secondary"
                      disabled={busy || !note.trim()}
                      onClick={() => void transition("open")}
                    >
                      <RotateCcw size={15} />
                      退回队列
                    </button>
                    <button
                      className="primary"
                      disabled={busy || !note.trim()}
                      onClick={() => void transition("resolved")}
                    >
                      <Check size={16} />
                      标为已解决
                    </button>
                  </>
                ) : (
                  <button
                    className="primary"
                    disabled={busy || !note.trim()}
                    onClick={() => void transition("open")}
                  >
                    <RotateCcw size={16} />
                    重新打开工单
                  </button>
                )}
              </div>
            </div>
          )}
          <section className="history">
            <h3>
              <History size={17} />
              处理记录 <small>{data.events.length}</small>
            </h3>
            {!data.events.length && <p>这张历史工单尚无操作记录。</p>}
            <ol className="timeline">
              {data.events
                .slice()
                .reverse()
                .map((e) => (
                  <li key={e.version} className={e.kind}>
                    <div className="history-line">
                      <i />
                      <strong>{verbs[e.kind]}</strong>
                      <span>{e.actor}</span>
                      <time dateTime={e.created_at}>{date(e.created_at)}</time>
                    </div>
                    {e.note && <p className="preserve-space">{e.note}</p>}
                  </li>
                ))}
            </ol>
            <details className="compact-details">
              <summary>工单与请求编号</summary>
              <code>工单 {ticket.id}</code>
              {data.events.map(
                (e) =>
                  e.request_id && (
                    <code key={e.version}>
                      v{e.version} {e.request_id}
                    </code>
                  ),
              )}
            </details>
          </section>
        </>
      )}
    </article>
  );
}
