import { useEffect, useState, type FormEvent } from "react";
import {
  BookOpen,
  Check,
  ChevronDown,
  FileText,
  History,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Send,
  X,
} from "lucide-react";
import {
  api,
  ApiError,
  jsonBody,
  type Document,
  type Job,
  type Info,
  type Session,
} from "./api";
import { Badge, Empty, ErrorBox, useTask } from "./ui";

type Manual = Document & { can_edit: boolean };
type Summary = Omit<Manual, "text">;
type Page = { items: Summary[]; next_cursor: string | null };
type Edit = { title: string; text: string; id?: string };
const blank = { title: "", text: "" };

export function Library({
  session,
  info,
  active,
}: {
  session: Session;
  info: Info | null;
  active: boolean;
}) {
  const token = session.access_token,
    agent = session.user.role === "agent";
  const [page, setPage] = useState<Page>({ items: [], next_cursor: null });
  const [filter, setFilter] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [reading, setReading] = useState<Manual | null>(null);
  const [versions, setVersions] = useState<Document[]>([]);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [original, setOriginal] = useState<Edit>(blank);
  const [notice, setNotice] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobError, setJobError] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [lastJob, setLastJob] = useState("");
  const [revision, setRevision] = useState(0);
  const task = useTask();
  const dirty =
    !!edit && (edit.title !== original.title || edit.text !== original.text);

  function refresh() {
    setCursor(null);
    setReading(null);
    setVersions([]);
    setRevision((n) => n + 1);
  }
  function start(doc: Manual | null) {
    if (dirty && !window.confirm("替换未保存的手册内容吗？")) return;
    const form = doc ? { title: doc.title, text: doc.text, id: doc.id } : blank;
    setEdit(form);
    setOriginal(form);
    setNotice("");
    requestAnimationFrame(() =>
      document.querySelector<HTMLInputElement>(".editor input")?.focus(),
    );
  }

  useEffect(() => {
    if (!active) return;
    const ac = new AbortController();
    const params = new URLSearchParams({ q: filter.trim() });
    if (cursor) params.set("after", cursor);
    setLoading(true);
    const handle = setTimeout(
      () => {
        api<Page>("/api/manuals?" + params, token, { signal: ac.signal })
          .then((result) => {
            if (ac.signal.aborted) return;
            setPage((old) => ({
              items: cursor
                ? [
                    ...new Map(
                      [...old.items, ...result.items].map((x) => [x.id, x]),
                    ).values(),
                  ]
                : result.items,
              next_cursor: result.next_cursor,
            }));
            setError("");
          })
          .catch((e) => {
            if (!ac.signal.aborted) setError(e.message);
          })
          .finally(() => {
            if (!ac.signal.aborted) setLoading(false);
          });
      },
      filter ? 180 : 0,
    );
    return () => {
      ac.abort();
      clearTimeout(handle);
    };
  }, [active, filter, cursor, revision, token]);
  useEffect(() => {
    if (!agent || !active) return;
    const ac = new AbortController();
    let timer: number | undefined;
    let delay = 900;
    let failures = 0;
    function schedule() {
      timer = window.setTimeout(poll, delay);
      delay = Math.min(8000, delay * 1.6);
    }
    async function poll() {
      try {
        const items = await api<Job[]>("/jobs", token, { signal: ac.signal });
        if (ac.signal.aborted) return;
        // Team history is bounded. A newer batch can push our job off the list.
        let item = items.find((x) => x.id === lastJob);
        if (lastJob && !item) {
          item = await api<Job>("/jobs/" + encodeURIComponent(lastJob), token, {
            signal: ac.signal,
          });
          if (ac.signal.aborted) return;
          items.unshift(item);
        }
        failures = 0;
        setJobError("");
        setJobs(items);
        if (item && item.status !== "queued") {
          setLastJob("");
          setNotice(
            "《" +
              item.title +
              "》v" +
              item.doc_version +
              " " +
              (item.status === "completed"
                ? "发布完成"
                : item.status === "failed"
                  ? "发布失败，请核对任务信息"
                  : "已由新版替代"),
          );
          refresh();
          return;
        }
        if (items.some((j) => j.status === "queued")) schedule();
      } catch (e) {
        if (ac.signal.aborted) return;
        const transient = !(e instanceof ApiError) || e.status >= 500;
        if (transient && ++failures <= 3) {
          setJobError("发布状态暂时不可用，正在重新查询。");
          schedule();
          return;
        }
        setJobError(
          transient
            ? "无法读取发布状态，请点刷新手册核对结果，避免重复提交。"
            : e.message,
        );
      }
    }
    void poll();
    return () => {
      ac.abort();
      clearTimeout(timer);
    };
  }, [token, revision, agent, active, lastJob]);

  async function read(item: Summary) {
    const doc = await api<Manual>(
      "/api/manuals/" + encodeURIComponent(item.id),
      token,
    );
    setReading(doc);
    setVersions([]);
    return doc;
  }
  function publish(e: FormEvent) {
    e.preventDefault();
    if (!edit) return;
    void task.run(async () => {
      const job = await api<Job>("/documents/imports", token, {
        method: "POST",
        body: jsonBody({ title: edit.title, text: edit.text, doc_id: edit.id }),
      });
      setEdit(null);
      setLastJob(job.id);
      setFilter("");
      setNotice("已提交 v" + job.doc_version + "，等待后台发布。");
      refresh();
    });
  }

  return (
    <div className="library">
      <div className="queue-toolbar">
        <div className="icon-input">
          <Search size={17} />
          <input
            aria-label="搜索手册"
            type="search"
            maxLength={100}
            value={filter}
            placeholder="按手册标题检索"
            onChange={(e) => {
              setFilter(e.target.value);
              setCursor(null);
              setReading(null);
            }}
          />
        </div>
        <button
          className="secondary reload"
          aria-label="刷新手册"
          disabled={task.busy || loading}
          onClick={refresh}
        >
          <RefreshCw size={16} />
          <span>刷新</span>
        </button>
        {agent && (
          <button
            className="primary"
            disabled={task.busy}
            onClick={() => start(null)}
          >
            <Plus size={17} />
            新增手册
          </button>
        )}
      </div>
      <ErrorBox error={task.error || error} />
      {notice && (
        <div
          role="status"
          className={"alert " + (notice.includes("失败") ? "error" : "success")}
        >
          {notice}
        </div>
      )}
      <div className={agent ? "library-grid" : ""}>
        <section className="card catalog">
          <div className="panel-heading">
            <span className="icon-tile">
              <BookOpen size={19} />
            </span>
            <h2>已发布的手册</h2>
          </div>
          {!page.items.length ? (
            <Empty>
              {loading ? "读取中…" : filter ? "没有匹配的手册" : "暂无可用手册"}
            </Empty>
          ) : (
            page.items.map((item) => (
              <article key={item.id} className="doc-row">
                <div className="doc-head">
                  <button
                    className="doc-title"
                    aria-expanded={reading?.id === item.id}
                    disabled={task.busy}
                    onClick={() =>
                      reading?.id === item.id
                        ? setReading(null)
                        : void task.run(async () => {
                            await read(item);
                          })
                    }
                  >
                    <FileText size={18} />
                    <strong>{item.title}</strong>
                    <span className="version">v{item.version}</span>
                    <ChevronDown size={16} />
                  </button>
                  {agent && item.can_edit && (
                    <button
                      className="icon-button"
                      disabled={task.busy}
                      aria-label={"编辑" + item.title}
                      title="编辑新版本"
                      onClick={() =>
                        void task.run(async () => start(await read(item)))
                      }
                    >
                      <Pencil size={16} />
                    </button>
                  )}
                </div>
                {reading?.id === item.id && (
                  <div className="manual-copy">
                    <p className="preserve-space">{reading.text}</p>
                    {reading.can_edit && (
                      <button
                        className="link-button"
                        disabled={task.busy}
                        onClick={() =>
                          void task.run(async () => {
                            const list = await api<Document[]>(
                              "/documents/" +
                                encodeURIComponent(item.id) +
                                "/versions",
                              token,
                            );
                            setVersions(list);
                          })
                        }
                      >
                        <History size={15} />
                        版本历史
                      </button>
                    )}
                    {versions.map((v) => (
                      <details key={v.version}>
                        <summary>
                          v{v.version} · {v.title}
                        </summary>
                        <p className="preserve-space">{v.text}</p>
                      </details>
                    ))}
                  </div>
                )}
              </article>
            ))
          )}
          {page.next_cursor && (
            <button
              className="load-more"
              disabled={loading}
              onClick={() => setCursor(page.next_cursor)}
            >
              加载更多手册
            </button>
          )}
        </section>
        {agent && (
          <aside className="publishing">
            {edit && (
              <form
                onSubmit={publish}
                className="editor card"
                data-unsaved={dirty}
              >
                <div className="panel-heading">
                  <h2>{edit.id ? "编辑新版本" : "新增手册"}</h2>
                  <button
                    type="button"
                    className="icon-button"
                    disabled={task.busy}
                    aria-label="关闭编辑器"
                    onClick={() => {
                      if (!dirty || window.confirm("放弃修改吗？"))
                        setEdit(null);
                    }}
                  >
                    <X size={18} />
                  </button>
                </div>
                <label>
                  手册标题
                  <input
                    required
                    maxLength={200}
                    disabled={task.busy}
                    value={edit.title}
                    onChange={(e) =>
                      setEdit({ ...edit, title: e.target.value })
                    }
                  />
                </label>
                <label>
                  手册正文
                  <textarea
                    required
                    rows={7}
                    maxLength={50000}
                    disabled={task.busy}
                    value={edit.text}
                    onChange={(e) => setEdit({ ...edit, text: e.target.value })}
                  />
                </label>
                <p className="footnote">
                  发布后本团队可检索。多次提交时以最后提交的版本为准。
                </p>
                <button
                  className="primary"
                  disabled={
                    task.busy ||
                    !edit.title.trim() ||
                    !edit.text.trim() ||
                    !dirty
                  }
                >
                  <Send size={16} />
                  提交发布
                </button>
              </form>
            )}
            <section className="card">
              <div className="panel-heading">
                <span className="icon-tile aqua">
                  <History size={18} />
                </span>
                <h2>发布记录</h2>
              </div>
              <ErrorBox error={jobError} />
              {info?.demo && (
                <p className="footnote">
                  {info.local_worker
                    ? "本地演示使用独立进程处理发布。"
                    : info.mq
                      ? "已配置消息队列。"
                      : "需要运行后台发布进程。"}
                </p>
              )}
              {!jobs.length ? (
                <Empty>尚无发布记录</Empty>
              ) : (
                jobs.map((j) => (
                  <div key={j.id} className="job">
                    <strong>{j.title}</strong>
                    <Badge status={j.status} />
                    <small>
                      v{j.doc_version} · 尝试 {j.attempts} 次{" "}
                      {j.error_code || ""}
                    </small>
                    {j.status === "completed" && <Check size={15} />}
                  </div>
                ))
              )}
            </section>
          </aside>
        )}
      </div>
    </div>
  );
}
