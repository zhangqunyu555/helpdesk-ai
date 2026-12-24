import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { api, ApiError, jsonBody, statusName } from "./api";
import { attemptStore, DraftBrowser, ConflictPanel } from "./DraftRecovery";
import type { Attempt } from "./DraftRecovery";
import type {
  AIResult,
  Document,
  Draft,
  Info,
  Job,
  Session,
  Ticket,
} from "./api";

type Page = "workbench" | "tickets" | "documents";
const pageNames: Record<Page, string> = {
  workbench: "创建工单",
  tickets: "工单列表",
  documents: "团队资料",
};

function useTask() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  async function run(task: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (error) {
      setError(error instanceof Error ? error.message : "操作失败，请重试。");
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return { busy, error, run };
}
function ErrorBox({ error }: { error: string }) {
  return error ? (
    <div role="alert" className="alert error">
      {error}
    </div>
  ) : null;
}
function Badge({ status }: { status: string }) {
  return (
    <span className={`badge ${status}`}>{statusName[status] || status}</span>
  );
}
function SectionTitle({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="section-title">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h2>{title}</h2>
      </div>
      {children}
    </div>
  );
}
function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <span className="empty-symbol">◇</span>
      <p>{children}</p>
    </div>
  );
}
function pretty(value: unknown) {
  return JSON.stringify(value, null, 2);
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [info, setInfo] = useState<Info | null>(null);
  const [page, setPage] = useState<Page>("workbench");
  const [refresh, setRefresh] = useState(0);
  const [connectionError, setConnectionError] = useState("");
  useEffect(() => {
    api<Info>("/api/info")
      .then(setInfo)
      .catch((error) => setConnectionError(error.message));
  }, []);
  function logout() {
    setSession(null);
    setPage("workbench");
  }
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a href="/" className="brand">
          <span className="brand-icon">H</span>
          <span>
            工单工作台<small>HELPDESK</small>
          </span>
        </a>
        <div className="nav-label">工作空间</div>
        <nav aria-label="主导航">
          {(Object.keys(pageNames) as Page[]).map((key, index) => (
            <button
              key={key}
              className={page === key ? "nav active" : "nav"}
              onClick={() => setPage(key)}
            >
              <span className="nav-number">0{index + 1}</span>
              {pageNames[key]}
              <span className="nav-arrow">↗</span>
            </button>
          ))}
        </nav>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <span>
            服务台 <span className="slash">/</span> {pageNames[page]}
          </span>
          <div className="topbar-right">
            <span
              className={`mode-pill ${info?.ai_mode === "langchain" ? "real" : ""}`}
            >
              <i />
              {info?.ai_mode === "langchain" ? "真实模型" : "模拟模型"}
            </span>
            {session && (
              <>
                <span className="user-label">{session.user.username}</span>
                <button className="link-button" onClick={logout}>
                  退出
                </button>
              </>
            )}
          </div>
        </header>
        <main>
          {connectionError && (
            <ErrorBox error={`无法读取服务状态：${connectionError}`} />
          )}
          {!session ? (
            <Login onLogin={setSession} />
          ) : (
            <div key={session.user.id}>
              <div className="page-heading">
                <div>
                  <span className="eyebrow">
                    {session.user.team_id.toUpperCase()} TEAM ·{" "}
                    {session.user.role === "agent" ? "处理人员" : "提交人"}
                  </span>
                  <h1>{pageNames[page]}</h1>
                </div>
                <div className="workspace-id">
                  专注问题，留好证据。
                  <span>资料、草稿与工单都受团队权限控制。</span>
                </div>
              </div>
              {page === "workbench" && (
                <Workbench
                  session={session}
                  info={info}
                  onCreated={() => setRefresh((value) => value + 1)}
                />
              )}
              {page === "tickets" && (
                <Tickets session={session} refresh={refresh} />
              )}
              {page === "documents" && (
                <Documents session={session} info={info} />
              )}
            </div>
          )}
        </main>
        <footer>
          HELPDESK AGENT{" "}
          <span>服务台</span>
        </footer>
      </div>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (session: Session) => void }) {
  const [username, setUsername] = useState("alpha-user");
  const [password, setPassword] = useState("");
  const task = useTask();
  function submit(event: FormEvent) {
    event.preventDefault();
    void task.run(async () => {
      onLogin(
        await api<Session>("/auth/login", undefined, {
          method: "POST",
          body: jsonBody({ username, password }),
        }),
      );
      setPassword("");
    });
  }
  return (
    <div className="login-layout">
      <section className="login-intro">
        <span className="eyebrow">把一次报修，变成完整的解决过程</span>
        <h1>
          从问题描述
          <br />到<span>可靠交付。</span>
        </h1>
        <p>
          AI 辅助梳理故障、查阅资料和整理草稿。你核对内容并确认，团队接手处理。
        </p>
        <div className="login-steps">
          <span>01 描述问题</span>
          <i>→</i>
          <span>02 核对草稿</span>
          <i>→</i>
          <span>03 跟进工单</span>
        </div>
        <div className="demo-note">
          你可以直接创建工单，也可以先让助手查看手册。
        </div>
      </section>
      <form className="card login-card" onSubmit={submit}>
        <span className="eyebrow">欢迎回来</span>
        <h2>登录工作空间</h2>
        <p className="muted">使用本地演示账号继续。</p>
        <label>
          账号
          <input
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            required
          />
        </label>
        <label>
          密码
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="密码见项目 README"
            required
          />
        </label>
        <ErrorBox error={task.error} />
        <button className="primary full" disabled={task.busy}>
          {task.busy ? "正在登录…" : "进入工作台 →"}
        </button>
        <div className="account-hint">
          <strong>演示账号</strong>
          <p>
            <code>alpha-user</code> 提交人
            <br />
            <code>alpha-agent</code> 处理人员
            <br />
            <code>beta-user</code> 另一团队
          </p>
          <small>登录凭证只留在当前页面内存中。刷新页面后需重新登录。</small>
        </div>
      </form>
    </div>
  );
}

function Workbench({
  session,
  info,
  onCreated,
}: {
  session: Session;
  info: Info | null;
  onCreated: () => void;
}) {
  const token = session.access_token;
  const task = useTask();
  const [message, setMessage] = useState("");
  const [strategy, setStrategy] = useState("single");
  const [result, setResult] = useState<AIResult | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [notice, setNotice] = useState("");
  const storage = attemptStore(session.user);
  const [pending, setPending] = useState<Attempt | null>(() => storage.read());
  const [durable, setDurable] = useState(true);
  const [browser, setBrowser] = useState(false);
  const [conflict, setConflict] = useState<Draft | null>(null);
  const [generating, setGenerating] = useState(false);
  const confirmAttempt = useRef<Attempt | null>(pending);
  const dirty = draft
    ? title !== draft.title || description !== draft.description
    : !!(title || description);
  const confirmed = draft?.status === "confirmed";
  const locked = task.busy || !!pending;
  useEffect(() => {
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  function remember(value: Attempt | null) {
    setDurable(storage.write(value));
    setPending(value);
    confirmAttempt.current = value;
  }
  function adopt(value: Draft) {
    setDraft(value);
    setTitle(value.title);
    setDescription(value.description);
    setConflict(null);
    setBrowser(false);
    setNotice("");
    setResult(null);
    setMessage("");
    confirmAttempt.current = null;
  }
  function latest(id: string) {
    return api<Draft>("/drafts/" + encodeURIComponent(id), token);
  }
  async function load(id: string) {
    if (dirty && !window.confirm("加载将替换未保存的文字，继续吗？")) return;
    const current = await latest(id);
    adopt(current);
    if (current.ticket_id) setNotice("已创建工单 " + current.ticket_id + "。");
  }
  async function revise(fn: () => Promise<void>) {
    setNotice("");
    setConflict(null);
    try {
      await fn();
    } catch (error) {
      if (draft && error instanceof ApiError && error.status === 409) {
        setConflict(await latest(draft.id));
        return;
      }
      throw error;
    }
  }
  const firstExcerpt = useRef<HTMLDetailsElement>(null);
  function revealExcerpt() {
    const row = firstExcerpt.current;
    if (!row) return;
    row.open = true;
    row.querySelector("summary")?.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center" });
  }
  async function lookup() {
    setNotice("");
    setResult(null);
    const value = await api<AIResult>("/api/manuals/search", token, {
      method: "POST",
      body: jsonBody({ query: message }),
    });
    setResult(value);
  }
  async function generate() {
    setGenerating(true);
    try {
      const value = await api<AIResult>("/ai/draft", token, {
        method: "POST",
        body: jsonBody({
          message,
          strategy,
          ...(draft && !confirmed
            ? { draft_id: draft.id, expected_version: draft.version }
            : {}),
        }),
      });
      if (value.draft) adopt(value.draft);
      setResult(value);
    } finally {
      setGenerating(false);
    }
  }
  async function save() {
    const saved = await api<Draft>(
      draft ? "/drafts/" + draft.id : "/drafts",
      token,
      {
        method: draft ? "PATCH" : "POST",
        body: jsonBody({
          title,
          description,
          ...(draft ? { expected_version: draft.version } : {}),
        }),
      },
    );
    adopt(saved);
    setNotice("草稿已保存，请核对后确认创建。");
  }
  async function recover() {
    if (!pending) return;
    try {
      const current = await latest(pending.id);
      const original = pending;
      remember(null);
      adopt(current);
      if (current.ticket_id) {
        setNotice("已创建工单 " + current.ticket_id + "，本次只核对了状态。");
        onCreated();
      } else if (current.version === original.version) {
        confirmAttempt.current = original;
        setNotice("当前仍是待确认版本。再次确认将使用原请求号。");
      } else {
        setNotice("服务器已有新版本，原确认请求已停止，请重新核对。");
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) remember(null);
      throw e;
    }
  }
  async function confirm(retry = false) {
    if (!retry && (!draft || dirty || confirmed || pending)) return;
    let attempt = retry ? pending : confirmAttempt.current;
    if (
      !retry &&
      draft &&
      (!attempt || attempt.id !== draft.id || attempt.version !== draft.version)
    )
      attempt = {
        id: draft.id,
        version: draft.version,
        key: crypto.randomUUID(),
      };
    if (!attempt) return;
    remember(attempt);
    setNotice("");
    setConflict(null);
    setBrowser(false);
    let ticket: Ticket;
    try {
      ticket = await api<Ticket>("/drafts/" + attempt.id + "/confirm", token, {
        method: "POST",
        headers: { "Idempotency-Key": attempt.key },
        body: jsonBody({ expected_version: attempt.version }),
      });
    } catch (e) {
      if (e instanceof ApiError && [403, 404, 409, 422].includes(e.status)) {
        remember(null);
        if (e.status === 409 && draft) {
          setConflict(await latest(attempt.id));
          return;
        }
        if (e.status === 409 && !draft) {
          await load(attempt.id);
          setNotice("原请求发生冲突，已载入最新草稿，请重新核对。");
          return;
        }
      }
      throw e;
    }
    remember(null);
    setNotice("已创建工单 " + ticket.id + "。可在工单列表查看进度。");
    onCreated();
    if (draft && draft.id === attempt.id) {
      setDraft({
        ...draft,
        status: "confirmed",
        ticket_id: ticket.id,
        version: attempt.version + 1,
      });
    } else {
      try {
        adopt(await latest(attempt.id));
      } catch {
        setNotice(
          "已创建工单 " + ticket.id + "。草稿读取失败，可稍后在列表核对。",
        );
        return;
      }
      setNotice("已创建工单 " + ticket.id + "。已核对原请求结果。");
    }
  }
  function clear() {
    if (
      (dirty || (draft && !confirmed)) &&
      !window.confirm(
        "另起一份？未保存的文字将丢失，已保存的内容可以从我的草稿找回。",
      )
    )
      return;
    setDraft(null);
    setTitle("");
    setDescription("");
    setResult(null);
    setMessage("");
    setNotice("");
    setConflict(null);
    setBrowser(false);
    confirmAttempt.current = null;
  }
  return (
    <>
      <div className="flow-strip">
        <span className="flow-step current">
          <b>1</b> 描述故障
        </span>
        <i>→</i>
        <span className={draft ? "flow-step current" : "flow-step"}>
          <b>2</b> 核对草稿
        </span>
        <i>→</i>
        <span className={confirmed ? "flow-step current" : "flow-step"}>
          <b>3</b> 确认建单
        </span>
      </div>
      <div className="draft-tools">
        <button
          className="secondary"
          disabled={locked}
          aria-expanded={browser}
          onClick={() => setBrowser(!browser)}
        >
          我的草稿
        </button>
        <p className="footnote">保存后可跨页面找回，确认前不会创建工单。</p>
      </div>
      {browser && (
        <DraftBrowser
          token={token}
          busy={locked}
          close={() => setBrowser(false)}
          pick={(id) => void task.run(() => load(id))}
        />
      )}
      {pending && !task.busy && (
        <section role="status" className="draft-warning">
          <strong>确认结果待核对 · 原版本 {pending.version}</strong>
          <p>
            服务端可能已经完成建单。先回查草稿，或用原请求号重试同一版本。
            {!durable && "浏览器禁止了临时存储，请在离开本页前核对。"}
          </p>
          <div className="button-row">
            <button
              className="secondary"
              onClick={() => void task.run(recover)}
            >
              核对服务端状态
            </button>
            <button
              className="link-button"
              onClick={() => void task.run(() => confirm(true))}
            >
              原请求重试
            </button>
          </div>
        </section>
      )}
      {conflict && (
        <ConflictPanel
          current={conflict}
          busy={locked}
          accept={() => {
            adopt(conflict);
            if (conflict.ticket_id)
              setNotice("已创建工单 " + conflict.ticket_id + "。");
          }}
          close={() => setConflict(null)}
        />
      )}
      <ErrorBox error={task.error} />
      {notice && (
        <div className="alert success" role="status">
          {notice}
        </div>
      )}
      <div className="workbench-grid">
        <section className="card">
          <SectionTitle eyebrow="AI ASSISTANT" title="先说说发生了什么">
            <span className="badge neutral">
              {info?.ai_mode === "langchain" ? "真实调用" : "模拟演示"}
            </span>
          </SectionTitle>
          {info?.ai_mode !== "langchain" && (
            <p className="soft-note">
              当前为确定性模拟，生成内容用于体验流程，不代表真实模型效果。切换策略也不会触发真实模型。
            </p>
          )}
          <label>
            故障描述
            <textarea
              disabled={locked}
              rows={7}
              value={message}
              maxLength={8000}
              onChange={(event) => {
                setMessage(event.target.value);
                if (result?.mode === "retrieval") setResult(null);
              }}
              placeholder="例如：A100 设备无法联网，网络灯闪烁，显示 E01；今天上午开始，重启一次仍失败。"
            />
          </label>
          <div className="lookup-row">
            <button
              className="secondary"
              disabled={
                locked || !message.trim() || message.trim().length > 500
              }
              onClick={() => void task.run(lookup)}
            >
              只查手册
            </button>
            <small>
              {message.trim().length > 500
                ? "查手册请将上面的描述缩短到 500 字以内。"
                : "按上面的描述找原文，不调用模型，不改草稿。"}
            </small>
          </div>
          <div className="form-row">
            <label className="grow">
              辅助策略
              <select
                disabled={locked}
                value={strategy}
                onChange={(event) => setStrategy(event.target.value)}
              >
                <option value="single">单 Agent · 默认</option>
                <option value="multi">多 Agent · 分工实验</option>
                <option value="fixed">固定流程 · 对照实验</option>
              </select>
            </label>
            <button
              className="primary"
              disabled={locked || !message.trim() || dirty}
              onClick={() => void task.run(() => revise(generate))}
            >
              {generating
                ? "正在生成…"
                : draft && !confirmed
                  ? "继续完善草稿"
                  : "生成草稿 ↗"}
            </button>
          </div>
          {dirty && (
            <small className="warning-text">
              请先保存对草稿的修改，再让 AI 继续完善。
            </small>
          )}
          {result && (
            <div className="ai-answer">
              <div className="answer-label">
                {result.mode === "retrieval" ? (
                  <>
                    手册查询 <span>只读检索</span>
                  </>
                ) : (
                  <>
                    助手回复{" "}
                    <span>
                      {result.mode === "fake" ? "模拟" : "真实"} /{" "}
                      {result.strategy}
                    </span>
                  </>
                )}
              </div>
              <p role="status">{result.answer}</p>
              {result.mode === "retrieval" && result.sources.length > 0 && (
                <button className="link-button" onClick={revealExcerpt}>
                  查看匹配原文 ↓
                </button>
              )}
            </div>
          )}
        </section>
        <section className="card draft-card">
          <SectionTitle eyebrow="REVIEW & CONFIRM" title="你的工单草稿">
            <button className="link-button" disabled={locked} onClick={clear}>
              新建草稿
            </button>
          </SectionTitle>
          <div className="draft-meta">
            {draft ? (
              <>
                <span>版本 {draft.version}</span>
                <span>
                  {confirmed ? "已确认" : dirty ? "有未保存修改" : "已保存"}
                </span>
              </>
            ) : (
              <span>可以由 AI 生成，也可以直接填写。</span>
            )}
          </div>
          <label>
            工单标题
            <input
              maxLength={120}
              value={title}
              disabled={confirmed || locked}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="用一句话说明故障"
            />
          </label>
          <label>
            故障详情
            <textarea
              rows={9}
              maxLength={8000}
              value={description}
              disabled={confirmed || locked}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="设备、现象、时间、错误码和已尝试操作"
            />
          </label>
          <div className="button-row">
            <button
              className="secondary"
              disabled={
                locked ||
                confirmed ||
                !title.trim() ||
                !description.trim() ||
                (!!draft && !dirty)
              }
              onClick={() => void task.run(() => revise(save))}
            >
              {draft ? "保存修改" : "保存草稿"}
            </button>
            <button
              className="primary"
              disabled={locked || !draft || dirty || confirmed}
              onClick={() => void task.run(() => confirm())}
            >
              {confirmed ? "已创建工单 ✓" : "确认创建工单"}
            </button>
          </div>
          {draft && (
            <details className="compact-details">
              <summary>草稿标识与重新加载</summary>
              <code className="break-all">{draft.id}</code>
              <button
                className="link-button"
                disabled={locked}
                onClick={() => void task.run(() => load(draft.id))}
              >
                加载最新版本
              </button>
            </details>
          )}
          <p className="footnote">
            确认只提交当前已保存版本。请求中断后可先回查，再决定是否重试。
          </p>
        </section>
      </div>
      {result && (
        <section className="card evidence">
          <SectionTitle
            eyebrow="EVIDENCE"
            title={
              result.mode === "retrieval" ? "手册检索结果" : "这次建议的依据"
            }
          />
          <div className="evidence-grid">
            <div>
              <h3>资料与引用</h3>
              {result.citations.length > 0 && (
                <p className="soft-note">
                  回答引用了 {result.citations.length}{" "}
                  段原文。请展开对应资料，核对原文能否支持结论。
                </p>
              )}
              {result.sources.length ? (
                result.sources.map((source, index) => (
                  <details
                    ref={index === 0 ? firstExcerpt : undefined}
                    key={`${source.id}-${index}`}
                  >
                    <summary>
                      {source.title || source.id}{" "}
                      {source.version ? `· v${source.version}` : ""}
                    </summary>
                    {source.matched_terms?.length ? (
                      <p className="footnote">
                        匹配 {source.matched_terms.join("、")} · 片段第{" "}
                        {(source.excerpt_start ?? 0) + 1} 至{" "}
                        {source.excerpt_end} 字
                      </p>
                    ) : null}
                    {result.citations
                      .filter(
                        (c) =>
                          c.source_type === source.type &&
                          c.source_id === source.id &&
                          c.version === source.version &&
                          source.excerpt?.includes(c.quote),
                      )
                      .map((c, i) => (
                        <blockquote key={i}>回答引用　{c.quote}</blockquote>
                      ))}
                    <p className="preserve-space">
                      {source.excerpt || "工单来源，详情由权限控制。"}
                    </p>
                    <code>{source.id}</code>
                  </details>
                ))
              ) : (
                <p className="muted">本次没有检索来源。</p>
              )}
              {result.citations.map((citation, index) => (
                <blockquote key={index}>
                  {citation.quote}
                  <small>
                    {citation.source_id}
                    {citation.version ? ` · v${citation.version}` : ""}
                  </small>
                </blockquote>
              ))}
            </div>
            <div>
              <h3>执行记录</h3>
              <div className="metric-grid">
                <div>
                  <strong>
                    {Math.round(result.metrics.elapsed_ms)}
                    <small>ms</small>
                  </strong>
                  <span>服务处理耗时</span>
                </div>
                <div>
                  <strong>{result.metrics.model_calls}</strong>
                  <span>模型调用</span>
                </div>
                <div>
                  <strong>{result.metrics.tool_calls}</strong>
                  <span>工具调用</span>
                </div>
              </div>
              <p className="muted">
                {result.usage
                  ? `Token：输入 ${result.usage.input_tokens} / 输出 ${result.usage.output_tokens} / 合计 ${result.usage.total_tokens}`
                  : result.mode === "retrieval"
                    ? "本次只查授权资料，没有调用模型或修改草稿。"
                    : result.mode === "fake"
                      ? "模拟模式未调用真实模型，没有真实 Token 成本。"
                      : "供应商未提供完整 Token 用量，不推算成本。"}
              </p>
              <details>
                <summary>展开执行轨迹</summary>
                <pre>{pretty(result.trace)}</pre>
              </details>
            </div>
          </div>
        </section>
      )}
    </>
  );
}

function Tickets({ session, refresh }: { session: Session; refresh: number }) {
  const [items, setItems] = useState<Ticket[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const requestId = useRef(0);
  const task = useTask();
  async function load(append = false) {
    const id = ++requestId.current;
    setLoading(true);
    setLoadError("");
    const query = new URLSearchParams({
      limit: "10",
      ...(filter ? { status: filter } : {}),
      ...(append && cursor ? { cursor } : {}),
    });
    try {
      const page = await api<{ items: Ticket[]; next_cursor: string | null }>(
        `/api/tickets?${query}`,
        session.access_token,
      );
      if (id === requestId.current) {
        setItems((previous) =>
          append ? [...previous, ...page.items] : page.items,
        );
        setCursor(page.next_cursor);
      }
    } catch (error) {
      if (id === requestId.current) setLoadError((error as Error).message);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }
  useEffect(() => {
    void load();
    return () => {
      requestId.current += 1;
    };
  }, [filter, refresh]);
  async function advance(ticket: Ticket) {
    await api<Ticket>(`/tickets/${ticket.id}`, session.access_token, {
      method: "PATCH",
      body: jsonBody({
        status: ticket.status === "open" ? "in_progress" : "resolved",
        expected_version: ticket.version,
      }),
    });
    await load();
  }
  return (
    <section className="card">
      <SectionTitle
        eyebrow="TICKETS"
        title={
          session.user.role === "agent" ? "团队待办与处理记录" : "我的工单"
        }
      >
        <button
          className="secondary small"
          disabled={loading || task.busy}
          onClick={() => void load()}
        >
          刷新列表
        </button>
      </SectionTitle>
      <div className="tabs" role="group" aria-label="工单状态筛选">
        {[
          ["", "全部"],
          ["open", "待处理"],
          ["in_progress", "处理中"],
          ["resolved", "已解决"],
        ].map(([value, label]) => (
          <button
            key={value}
            className={filter === value ? "selected" : ""}
            onClick={() => setFilter(value)}
          >
            {label}
          </button>
        ))}
      </div>
      <ErrorBox error={loadError || task.error} />
      {!items.length && !loading && <Empty>当前没有符合条件的工单。</Empty>}
      {items.map((ticket) => (
        <article key={ticket.id} className="ticket-item">
          <div className="ticket-main">
            <div className="ticket-title">
              <h3>{ticket.title}</h3>
              <Badge status={ticket.status} />
            </div>
            <p className="preserve-space">{ticket.description}</p>
            <div className="ticket-meta">
              <code>{ticket.id}</code>
              <span>v{ticket.version}</span>
              <span>{new Date(ticket.created_at).toLocaleString("zh-CN")}</span>
            </div>
          </div>
          {session.user.role === "agent" && ticket.status !== "resolved" && (
            <button
              className="secondary small"
              disabled={task.busy || loading}
              onClick={() => void task.run(() => advance(ticket))}
            >
              {ticket.status === "open" ? "开始处理" : "标记解决"} →
            </button>
          )}
        </article>
      ))}
      {loading && (
        <p className="loading" role="status">
          正在加载工单…
        </p>
      )}
      {cursor && (
        <button
          className="secondary full load-more"
          disabled={loading || task.busy}
          onClick={() => void load(true)}
        >
          加载更多
        </button>
      )}
      <p className="footnote">
        当前已显示 {items.length} 条。
        {session.user.role === "agent"
          ? "处理人员只看到本团队的工单。"
          : "这里只显示你本人提交的工单。"}
      </p>
    </section>
  );
}

function Documents({ session, info }: { session: Session; info: Info | null }) {
  const token = session.access_token;
  const isAgent = session.user.role === "agent";
  const [documents, setDocuments] = useState<Document[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [docId, setDocId] = useState("");
  const [jobId, setJobId] = useState("");
  const [versions, setVersions] = useState<Document[]>([]);
  const [notice, setNotice] = useState("");
  const task = useTask();
  async function refresh() {
    const [docs, tasks] = await Promise.all([
      api<Document[]>("/documents", token),
      isAgent ? api<Job[]>("/jobs", token) : Promise.resolve([]),
    ]);
    setDocuments(docs);
    setJobs(tasks);
  }
  useEffect(() => {
    void task.run(refresh);
  }, []);
  async function submit(event: FormEvent) {
    event.preventDefault();
    void task.run(async () => {
      const job = await api<Job>("/documents/imports", token, {
        method: "POST",
        body: jsonBody({
          title,
          text,
          ...(docId.trim() ? { doc_id: docId.trim() } : {}),
        }),
      });
      setNotice(
        `已提交版本 v${job.doc_version}，任务 ${job.id}。发布完成后资料才会用于检索。`,
      );
      setJobId(job.id);
      setDocId(job.doc_id);
      await refresh();
    });
  }
  return (
    <>
      <ErrorBox error={task.error} />
      {notice && (
        <div className="alert success" role="status">
          {notice}
        </div>
      )}
      <div className={isAgent ? "documents-grid" : ""}>
        <section className="card">
          <SectionTitle eyebrow="KNOWLEDGE" title="当前可用资料">
            <button
              className="link-button"
              disabled={task.busy}
              onClick={() => void task.run(refresh)}
            >
              刷新
            </button>
          </SectionTitle>
          <p className="muted">公共资料与本团队已发布的最新版本。</p>
          {documents.map((document) => (
            <details key={document.id} className="document-item">
              <summary>
                <span>{document.title}</span>
                <span className="badge neutral">v{document.version}</span>
              </summary>
              <p className="preserve-space">{document.text}</p>
              <code className="break-all">{document.id}</code>
              {isAgent && (
                <div className="button-row">
                  <button
                    className="link-button"
                    disabled={task.busy}
                    onClick={() => {
                      setDocId(document.id);
                      setTitle(document.title);
                      setText(document.text);
                      setVersions([]);
                    }}
                  >
                    以此编辑新版本
                  </button>
                  <button
                    className="link-button"
                    disabled={task.busy}
                    onClick={() =>
                      void task.run(async () =>
                        setVersions(
                          await api<Document[]>(
                            `/documents/${document.id}/versions`,
                            token,
                          ),
                        ),
                      )
                    }
                  >
                    版本历史
                  </button>
                </div>
              )}
            </details>
          ))}
          {!documents.length && <Empty>尚无可用资料。</Empty>}
          {versions.length > 0 && (
            <div className="version-history">
              <h3>已发布版本历史</h3>
              {versions.map((version) => (
                <details key={version.version}>
                  <summary>
                    v{version.version} · {version.title}{" "}
                    {version.is_current ? "（当前）" : ""}
                  </summary>
                  <p className="preserve-space">{version.text}</p>
                </details>
              ))}
            </div>
          )}
        </section>
        {isAgent && (
          <form className="card" onSubmit={submit}>
            <SectionTitle eyebrow="PUBLISH" title="导入团队资料" />
            <p className="soft-note">
              只发布到自己的团队。公共资料不可在这里修改；导入先进入后台任务，旧任务不会覆盖后来提交的版本。
            </p>
            <label>
              资料 ID <span className="optional">留空即新建</span>
              <input
                value={docId}
                onChange={(event) => setDocId(event.target.value)}
                maxLength={64}
                placeholder="更新已有资料时填写其 ID"
              />
            </label>
            <label>
              标题
              <input
                required
                maxLength={200}
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>
            <label>
              正文
              <textarea
                required
                rows={9}
                maxLength={50000}
                value={text}
                onChange={(event) => setText(event.target.value)}
                placeholder="使用公开或自编资料，不导入公司内部信息。"
              />
            </label>
            <div className="button-row">
              <button
                className="primary"
                disabled={task.busy || !title.trim() || !text.trim()}
              >
                提交导入
              </button>
              <button
                type="button"
                className="secondary"
                disabled={task.busy}
                onClick={() => {
                  setDocId("");
                  setTitle("");
                  setText("");
                  setVersions([]);
                }}
              >
                清空新建
              </button>
            </div>
            <p className="footnote">
              {info?.mq
                ? "后台消息队列已配置。刷新任务列表查看进度。"
                : "本地任务模式：需运行任务处理程序后再刷新结果。"}
            </p>
          </form>
        )}
      </div>
      {isAgent && (
        <section className="card section-gap">
          <SectionTitle eyebrow="BACKGROUND JOBS" title="导入任务">
            <button
              className="secondary small"
              disabled={task.busy}
              onClick={() => void task.run(refresh)}
            >
              刷新任务与资料
            </button>
          </SectionTitle>
          <div className="form-row">
            <label className="grow">
              查询任务 ID
              <input
                value={jobId}
                onChange={(event) => setJobId(event.target.value)}
                placeholder="输入任务 ID"
              />
            </label>
            <button
              className="secondary"
              disabled={task.busy || !jobId.trim()}
              onClick={() =>
                void task.run(async () => {
                  const found = await api<Job>(
                    `/jobs/${encodeURIComponent(jobId.trim())}`,
                    token,
                  );
                  setJobs((previous) => [
                    found,
                    ...previous.filter((job) => job.id !== found.id),
                  ]);
                })
              }
            >
              查询
            </button>
          </div>
          {jobs.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>资料 / 版本</th>
                    <th>任务状态</th>
                    <th>尝试次数</th>
                    <th>任务 ID</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((job) => (
                    <tr key={job.id}>
                      <td>
                        <strong>{job.title}</strong>
                        <small>
                          v{job.doc_version} · {job.doc_id}
                        </small>
                      </td>
                      <td>
                        <Badge status={job.status} />
                        {job.error_code && <small>{job.error_code}</small>}
                      </td>
                      <td>{job.attempts}</td>
                      <td>
                        <code>{job.id}</code>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>尚未提交资料导入任务。</Empty>
          )}
        </section>
      )}
    </>
  );
}
