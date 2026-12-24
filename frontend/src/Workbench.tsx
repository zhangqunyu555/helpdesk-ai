import { useEffect, useRef, useState } from "react";
import {
  FileClock,
  SquarePen,
  ArrowRight,
  BookOpen,
  Sparkles,
} from "lucide-react";
import {
  api,
  ApiError,
  jsonBody,
  type AIResult,
  type Draft,
  type Info,
  type Session,
  type Ticket,
} from "./api";
import {
  attemptStore,
  draftSaveStore,
  DraftBrowser,
  ConflictPanel,
  type Attempt,
} from "./DraftRecovery";
import { ErrorBox, SectionTitle, pretty, useTask } from "./ui";
import { MemoryPanel, type Choice } from "./MemoryPanel";
function manualMethod(result: AIResult) {
  for (const step of result.trace) {
    if (!step || typeof step !== "object" || !("retrieval" in step)) continue;
    if (step.retrieval === "hybrid") return "语义与关键词检索";
    if (step.retrieval === "lexical_fallback")
      return "语义检索忙，已改用关键词";
    if (step.retrieval === "scan" || step.retrieval === "lexical")
      return "关键词检索";
  }
  return "";
}

export function Workbench({
  session,
  info,
  onCreated,
  onInspect,
}: {
  session: Session;
  info: Info | null;
  onCreated: (id: string) => void;
  onInspect: (id: string) => void;
}) {
  const token = session.access_token;
  const task = useTask();
  const [message, setMessage] = useState("");
  const [choice, choose] = useState<Choice>({});
  const [memoryTick, refreshMemory] = useState(0);
  const [strategy, setStrategy] = useState("guarded");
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
  const saveReceipt = draftSaveStore(session.user);
  const [toCheck, setToCheck] = useState<string | null>(() =>
    saveReceipt.read(),
  );
  const saveAttempt = useRef<{
    path: string;
    body: string;
    key: string;
  } | null>(null);
  const confirmAttempt = useRef<Attempt | null>(pending);
  const dirty = draft
    ? title !== draft.title || description !== draft.description
    : !!(title || description);
  const confirmed = draft?.status === "confirmed";
  const canGenerate = info?.ai_mode === "fake" || info?.ai_mode === "langchain";
  const [refs, setRefs] = useState<
    Array<{
      current: boolean;
      title?: string;
      version?: number;
      quote?: string;
    }>
  >([]);
  const [sourceWarning, setSourceWarning] = useState("");
  const [revision, reloadEvidence] = useState(0);
  useEffect(() => {
    setRefs([]);
    setSourceWarning("");
    if (!draft || confirmed) return;
    const field = new AbortController();
    api<{ version: number; items: typeof refs }>(
      "/drafts/" + encodeURIComponent(draft.id) + "/evidence",
      token,
      { signal: field.signal },
    )
      .then((data) => {
        if (field.signal.aborted) return;
        if (data.version === draft.version) setRefs(data.items);
        else setSourceWarning("有更新的草稿，请加载最新版本。");
      })
      .catch(() => {
        if (!field.signal.aborted)
          setSourceWarning("未能读取资料依据，提交时将再次核对。");
      });
    return () => field.abort();
  }, [draft, token, confirmed, revision]);
  const locked = task.busy || !!pending || !!toCheck;
  const stale = refs.some((r) => !r.current);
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
    saveAttempt.current = null;
    choose({});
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
      if (error instanceof ApiError && error.code === "AI_SOURCE_CHANGED") {
        reloadEvidence((n) => n + 1);
        setResult(null);
        throw error;
      }
      if (
        draft &&
        error instanceof ApiError &&
        !error.code.startsWith("MEMORY_") &&
        !error.code.startsWith("GENERATION_") &&
        error.status === 409
      ) {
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
  function rememberSave(key: string | null) {
    setDurable(saveReceipt.write(key));
    setToCheck(key);
  }
  async function recoverSave() {
    if (!toCheck) return;
    try {
      const stored = await api<{ draft: Draft; saved_version: number }>(
        "/api/drafts/receipt",
        token,
        { headers: { "Idempotency-Key": toCheck } },
      );
      adopt(stored.draft);
      rememberSave(null);
      refreshMemory((i) => i + 1);
      setNotice(
        "已找回草稿。起草时为版本 " +
          stored.saved_version +
          "，当前为版本 " +
          stored.draft.version +
          "。本次未调用模型。",
      );
    } catch (e) {
      if (e instanceof ApiError && e.code === "DRAFT_RECEIPT_NOT_FOUND") {
        setNotice(
          "暂未查到保存回执。请求可能仍在处理，助手追问也不会保存草稿。稍后再查，或返回编辑并核对我的草稿与记忆。",
        );
        refreshMemory((i) => i + 1);
        return;
      }
      throw e;
    }
  }
  async function postDraft<T>(
    path: "/ai/draft" | "/drafts",
    body: string,
  ): Promise<T> {
    const previous = saveAttempt.current;
    const key =
      previous?.path === path && previous.body === body
        ? previous.key
        : crypto.randomUUID();
    saveAttempt.current = { path, body, key };
    rememberSave(key);
    try {
      const saved = await api<T>(path, token, {
        method: "POST",
        headers: { "Idempotency-Key": key },
        body,
      });
      saveAttempt.current = null;
      rememberSave(null);
      return saved;
    } catch (e) {
      if (
        e instanceof ApiError &&
        e.status < 500 &&
        e.status !== 408 &&
        e.code !== "GENERATION_IN_PROGRESS"
      ) {
        rememberSave(null);
        saveAttempt.current = null;
      }
      throw e;
    }
  }
  async function generate() {
    const body = jsonBody({
      message,
      strategy: info?.ai_mode === "langchain" ? strategy : "single",
      memory: Object.values(choice).some(Boolean) ? choice : undefined,
      ...(draft && !confirmed
        ? { draft_id: draft.id, expected_version: draft.version }
        : {}),
    });
    setGenerating(true);
    try {
      const value = await postDraft<AIResult>("/ai/draft", body);
      if (value.draft) adopt(value.draft);
      if (value.saved_version) refreshMemory((i) => i + 1);
      if (value.memory) {
        choose({});
        refreshMemory((i) => i + 1);
        if (value.memory.context_revision && value.blocking_issues?.length) {
          setMessage("");
          setNotice("已暂存本次描述。补充时请勾选「继续上次报修」。");
        }
      }
      setResult(value);
    } finally {
      setGenerating(false);
    }
  }
  async function save() {
    const body = jsonBody({
      title,
      description,
      ...(draft ? { expected_version: draft.version } : {}),
    });
    const saved = draft
      ? await api<Draft>("/drafts/" + draft.id, token, {
          method: "PATCH",
          body,
        })
      : await postDraft<Draft>("/drafts", body);
    adopt(saved);
    if (saved.ticket_id) {
      setNotice("这份草稿已经提交，工单号 " + saved.ticket_id + "。");
    } else if (!draft && saved.version !== 1) {
      setNotice("这份草稿已更新，已载入最新版本，请重新核对。");
    } else {
      setNotice("草稿已保存，请核对后确认创建。");
    }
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
        onCreated(current.ticket_id);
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
        if (e.code === "AI_SOURCE_CHANGED") {
          setResult(null);
          if (!draft) await load(attempt.id);
          reloadEvidence((n) => n + 1);
          throw e;
        }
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
    onCreated(ticket.id);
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
    saveAttempt.current = null;
    setDraft(null);
    choose({});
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
      <div className="work-top" data-unsaved={dirty || !!message}>
        <div className="flow-strip">
          <span className="flow-step current">
            <b>1</b> 描述故障
          </span>
          <i />
          <span className={"flow-step " + (draft || dirty ? "current" : "")}>
            <b>2</b> 核对草稿
          </span>
          <i />
          <span className={"flow-step " + (confirmed ? "current" : "")}>
            <b>3</b> 提交工单
          </span>
        </div>
        <button
          className="secondary"
          disabled={locked}
          aria-expanded={browser}
          onClick={() => setBrowser(!browser)}
        >
          <FileClock size={16} />
          我的草稿
        </button>
      </div>
      {browser && (
        <DraftBrowser
          token={token}
          busy={locked}
          close={() => setBrowser(false)}
          pick={(id) => void task.run(() => load(id))}
        />
      )}
      {toCheck && !task.busy && (
        <section role="status" className="draft-warning">
          <strong>起草结果待核对</strong>
          <p>
            先检查服务端是否已经保存。核对只查询本人的草稿，不再请求模型。
            {!durable && "浏览器禁止了临时存储，请在离开本页前核对。"}
          </p>
          <div className="button-row">
            <button
              className="secondary"
              onClick={() => void task.run(recoverSave)}
            >
              找回起草结果
            </button>
            <button
              className="link-button"
              onClick={() => {
                rememberSave(null);
                setNotice("已返回编辑。请先查看我的草稿，避免重复起草。");
              }}
            >
              返回编辑
            </button>
          </div>
        </section>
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
          <span>{notice}</span>
          {draft?.ticket_id && (
            <button
              className="link-button"
              onClick={() => onInspect(draft.ticket_id!)}
            >
              查看进度
              <ArrowRight size={15} />
            </button>
          )}
        </div>
      )}
      <div className="workbench-grid">
        <section className="card">
          <div className="panel-heading">
            <span className="icon-tile">
              {canGenerate ? <Sparkles size={19} /> : <BookOpen size={19} />}
            </span>
            <h2>{canGenerate ? "报修助手" : "查询手册"}</h2>
          </div>
          <p className="hint">
            {!canGenerate
              ? "输入型号或错误码，查阅手册后手动填写草稿。"
              : info?.ai_mode === "fake"
                ? "本地按规则整理描述，未连接外部模型。"
                : "请描述现场情况，避免填写密码或个人信息。"}
          </p>
          <label>
            故障描述
            <textarea
              disabled={locked}
              rows={6}
              value={message}
              maxLength={8000}
              onChange={(event) => {
                setMessage(event.target.value);
                if (result) setResult(null);
              }}
              placeholder="例如，二楼会议室的 A100 从早上开始无法联网，网络灯闪烁，重启过一次仍然失败。"
            />
          </label>
          <MemoryPanel
            token={token}
            locked={locked}
            canGenerate={canGenerate}
            editing={!!draft && !confirmed}
            selected={choice}
            choose={choose}
            inspect={onInspect}
            refresh={memoryTick}
          />
          {info?.ai_mode === "langchain" && (
            <label className="strategy">
              生成方式
              <select
                disabled={locked}
                value={strategy}
                onChange={(event) => setStrategy(event.target.value)}
              >
                <option value="guarded">受控起草 · 核对原文</option>
                {info.strategies?.includes("single") && (
                  <option value="single">单助手</option>
                )}
                {info.strategies?.includes("multi") && (
                  <option value="multi">诊断与起草分开</option>
                )}
                {info.strategies?.includes("fixed") && (
                  <option value="fixed">先检索，再起草</option>
                )}
              </select>
            </label>
          )}
          <div className="button-row">
            <button
              className="secondary"
              disabled={
                locked || !message.trim() || message.trim().length > 500
              }
              onClick={() => void task.run(lookup)}
            >
              <BookOpen size={16} />
              只查手册
            </button>
            {canGenerate && (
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
            )}
          </div>
          <p className="footnote">
            {message.trim().length > 500
              ? "查询手册请将描述缩短到 500 字以内。"
              : dirty && canGenerate
                ? "请先保存手动修改，再让助手继续完善。"
                : "只查手册不会调用生成模型或修改草稿。"}
          </p>
          {info?.demo && !message && !draft && !dirty && (
            <div className="example">
              <span>试一试</span>
              <button
                className="link-button"
                disabled={locked}
                onClick={() =>
                  setMessage(
                    "二楼会议室 A100 设备无法联网，网络灯闪烁，重启后仍未恢复。请生成报修草稿，引用手册关于网络指示灯的原文。",
                  )
                }
              >
                A100 无法联网 <ArrowRight size={15} />
              </button>
            </div>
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
                      {result.strategy === "guarded"
                        ? "受控起草"
                        : result.strategy}
                    </span>
                  </>
                )}
              </div>
              <p role="status">{result.answer}</p>
              {result.memory && (
                <p className="memory-notice">
                  {result.memory.resumed && "已接续上次报修。"}
                  {result.memory.profile_used && "已带入本次选择的常用设备。"}
                </p>
              )}
              {result.mode === "retrieval" && result.sources.length > 0 && (
                <button className="link-button" onClick={revealExcerpt}>
                  查看匹配原文 ↓
                </button>
              )}
            </div>
          )}
        </section>
        <section className="card draft-card">
          <div className="panel-heading">
            <span className="icon-tile aqua">
              <SquarePen size={18} />
            </span>
            <h2>工单草稿</h2>
            <button className="link-button" disabled={locked} onClick={clear}>
              新建草稿
            </button>
          </div>
          <div className="draft-meta">
            {draft ? (
              <>
                <span>版本 {draft.version}</span>
                <span>
                  {confirmed ? "已确认" : dirty ? "有未保存修改" : "已保存"}
                </span>
              </>
            ) : (
              <span>
                {canGenerate
                  ? "可由助手起草，也可以直接填写。"
                  : "请按现场情况填写并保存。"}
              </span>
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
              rows={6}
              maxLength={8000}
              value={description}
              disabled={confirmed || locked}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="设备、现象、时间、错误码和已尝试操作"
            />
          </label>
          {sourceWarning && <p className="warning-text">{sourceWarning}</p>}
          {refs.length > 0 && !confirmed && (
            <div className="ref-list">
              <strong>此版本引用的资料</strong>
              {refs.map((ref, n) =>
                ref.current ? (
                  <blockquote key={n}>
                    {ref.quote}
                    <small>
                      {ref.title} · v{ref.version}
                    </small>
                  </blockquote>
                ) : (
                  <p className="warning-text" key={n}>
                    资料已更改或不再可见。请重新生成或核实后编辑。
                  </p>
                ),
              )}
              {dirty && <small>保存人工修改后，新版本不会沿用旧引用。</small>}
            </div>
          )}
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
              disabled={locked || !draft || dirty || confirmed || stale}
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
          <p className="footnote">工单将提交给本团队的处理人。</p>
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
              {result.mode === "retrieval" && (
                <p className="footnote">{manualMethod(result)}</p>
              )}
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
                    {source.retrieval === "semantic" ||
                    source.matched_terms?.length ? (
                      <p className="footnote">
                        {source.retrieval === "semantic"
                          ? "语义匹配"
                          : "匹配 " + source.matched_terms?.join("、")}{" "}
                        · 片段第 {(source.excerpt_start ?? 0) + 1} 至{" "}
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
                  <strong>{result.metrics.model_calls ?? "未计量"}</strong>
                  <span>生成调用</span>
                </div>
                <div>
                  <strong>{result.metrics.tool_calls ?? "未计量"}</strong>
                  <span>工具调用</span>
                </div>
              </div>
              <p className="muted">
                {result.usage
                  ? `Token：输入 ${result.usage.input_tokens} / 输出 ${result.usage.output_tokens} / 合计 ${result.usage.total_tokens}`
                  : result.mode === "retrieval"
                    ? "本次只查授权资料，没有调用生成模型或修改草稿。"
                    : result.mode === "fake"
                      ? "模拟模式未调用真实模型，没有真实 Token 成本。"
                      : "供应商未提供完整 Token 用量，不推算成本。"}
              </p>
              {info?.demo && (
                <details>
                  <summary>展开执行轨迹</summary>
                  <pre>{pretty(result.trace)}</pre>
                </details>
              )}
            </div>
          </div>
        </section>
      )}
    </>
  );
}
