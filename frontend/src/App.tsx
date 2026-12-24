import { useEffect, useState } from "react";
import {
  ArrowRight,
  BookOpen,
  Boxes,
  Check,
  ClipboardList,
  Eye,
  EyeOff,
  FilePlus2,
  Fingerprint,
  Headphones,
  KeyRound,
  LogOut,
  Monitor,
  ShieldCheck,
  TicketCheck,
  UserRound,
} from "lucide-react";
import { api, jsonBody, type Info, type Session } from "./api";
import { ErrorBox, useTask } from "./ui";
import { Workbench } from "./Workbench";
import { TicketDesk } from "./TicketDesk";
import { Library } from "./Library";

type Page = "workbench" | "tickets" | "library";
const tabs = [
  { id: "workbench", name: "新建报修", Icon: FilePlus2 },
  { id: "tickets", name: "工单中心", Icon: ClipboardList },
  { id: "library", name: "知识库", Icon: BookOpen },
] as const;

function Brand() {
  return (
    <div className="brand">
      <span className="mark" aria-hidden="true">
        <svg width="27" height="27" viewBox="0 0 32 32" fill="none">
          <path d="M5 7a3 3 0 0 1 3-3h4v22l-7 3z" fill="white" />
          <path d="M20 6l7-3v22a3 3 0 0 1-3 3h-4z" fill="white" />
          <path d="M10 15l12-5v7l-12 5z" fill="#6ce5e2" />
        </svg>
      </span>
      Helpdesk
    </div>
  );
}

function Login({
  onLogin,
  info,
}: {
  onLogin: (s: Session) => void;
  info: Info | null;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const task = useTask();
  function login(name: string, secret: string) {
    void task.run(async () => {
      const session = await api<Session>("/auth/login", undefined, {
        method: "POST",
        body: jsonBody({ username: name.trim(), password: secret }),
      });
      onLogin(session);
    });
  }
  return (
    <main className="login-page">
      <section className="login-art">
        <Brand />
        <div className="intro">
          <span className="label-line">EQUIPMENT SUPPORT</span>
          <h1>设备服务台</h1>
          <p>提交报修，查阅手册，跟进每一次处理。</p>
          <div className="blueprint" aria-hidden="true">
            <div className="orbital one" />
            <div className="orbital two" />
            <div className="illustration">
              <div className="sheet-back" />
              <div className="sheet">
                <div className="sheet-top">
                  <TicketCheck size={34} />
                  <span />
                  <span />
                </div>
                <div className="line" />
                <div className="line short" />
                <div className="sheet-bottom">
                  <span />
                  <span />
                  <span />
                </div>
              </div>
              <div className="stamp">
                <Check size={42} strokeWidth={3} />
              </div>
            </div>
            <div className="satellite laptop">
              <Monitor size={30} />
            </div>
            <div className="satellite support">
              <Headphones size={30} />
            </div>
          </div>
        </div>
        <span className="art-foot">
          <ShieldCheck size={17} /> 身份验证 · 团队隔离 · 操作留痕
        </span>
      </section>
      <section className="login-side">
        <form
          className="login-card"
          onSubmit={(e) => {
            e.preventDefault();
            login(username, password);
          }}
        >
          <Brand />
          <h2>登录工作台</h2>
          <p className="muted">使用团队分配的账号继续。</p>
          <ErrorBox error={task.error} />
          <label>
            账号
            <span className="icon-input">
              <UserRound size={18} />
              <input
                required
                maxLength={80}
                autoComplete="username"
                placeholder="输入账号"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </span>
          </label>
          <label>
            密码
            <span className="icon-input">
              <KeyRound size={18} />
              <input
                required
                maxLength={256}
                type={visible ? "text" : "password"}
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="输入密码"
              />
              <button
                type="button"
                className="icon-button"
                aria-label={visible ? "隐藏密码" : "显示密码"}
                onClick={() => setVisible(!visible)}
              >
                {visible ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>
            </span>
          </label>
          <button
            className="primary sign-in"
            aria-label="进入工作台 →"
            type="submit"
            disabled={task.busy || !username.trim() || !password}
          >
            {task.busy ? "正在验证…" : "进入工作台"}
            <ArrowRight size={18} />
          </button>
          {info?.demo && (
            <aside className="demo-box">
              <strong>
                <Fingerprint size={16} /> 使用演示身份
              </strong>
              <div className="demo-options">
                {[
                  ["报修人", "alpha-user"],
                  ["处理人 A", "alpha-agent"],
                  ["处理人 B", "alpha-backup"],
                ].map(([label, name]) => (
                  <button
                    key={name}
                    type="button"
                    className="secondary"
                    disabled={task.busy}
                    onClick={() => login(name, "DemoPass123!")}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <p>示例数据仅供体验。请勿输入敏感信息。</p>
            </aside>
          )}
        </form>
      </section>
    </main>
  );
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [info, setInfo] = useState<Info | null>(null);
  const [page, setPage] = useState<Page>("workbench");
  const [seenLibrary, setSeenLibrary] = useState(false);
  const [highlight, setHighlight] = useState("");
  const [newVersion, setNewVersion] = useState(0);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    const ac = new AbortController();
    api<Info>("/api/info", undefined, { signal: ac.signal })
      .then(setInfo)
      .catch(() => {
        if (!ac.signal.aborted) setUnavailable(true);
      });
    return () => ac.abort();
  }, []);
  function go(next: Page) {
    if (page === "tickets" && next !== page) {
      if (document.querySelector('.ticket-detail[data-saving="true"]')) return;
      if (
        document.querySelector('.ticket-detail[data-unsaved="true"]') &&
        !window.confirm("放弃未提交的处理说明吗？")
      )
        return;
    }
    if (next === "library") setSeenLibrary(true);
    setPage(next);
    window.scrollTo({ top: 0 });
  }
  function login(value: Session) {
    setSession(value);
    setSeenLibrary(false);
    setHighlight("");
    go(value.user.role === "agent" ? "tickets" : "workbench");
  }
  function logout() {
    if (
      document.querySelector('[data-unsaved="true"]') &&
      !window.confirm("退出将丢失未保存的编辑，确定退出吗？")
    )
      return;
    setSession(null);
    setSeenLibrary(false);
    setHighlight("");
  }
  if (!session) return <Login onLogin={login} info={info} />;
  const user = session.user,
    agent = user.role === "agent";
  return (
    <div className="shell">
      <aside className="side">
        <Brand />
        <div className="org">
          <Boxes size={18} />
          <div>
            <small>当前团队</small>
            <strong>{user.team_id}</strong>
          </div>
        </div>
        <nav aria-label="工作台">
          {tabs.map(({ name, Icon, id }) => (
            <button
              key={id}
              className={page === id ? "active" : ""}
              aria-current={page === id ? "page" : undefined}
              onClick={() => go(id)}
            >
              <Icon size={19} />
              {name}
            </button>
          ))}
        </nav>
        <div className="account">
          <span className="avatar">{user.username[0].toUpperCase()}</span>
          <div>
            <strong>{user.username}</strong>
            <small>{agent ? "处理人" : "报修人"}</small>
          </div>
          <button
            className="icon-button"
            aria-label="退出登录"
            title="退出登录"
            onClick={logout}
          >
            <LogOut size={18} />
          </button>
        </div>
      </aside>
      <main className="main">
        <header className="page-head">
          <div>
            <h1>{tabs.find((t) => t.id === page)?.name}</h1>
            <p>
              {page === "tickets"
                ? agent
                  ? "查看团队队列，接手并跟进设备故障。"
                  : "查看你提交的报修与处理记录。"
                : page === "workbench"
                  ? "先保存草稿，核对内容后再提交。"
                  : "检索已发布的团队手册与公共资料。"}
            </p>
          </div>
          <div className="context">
            <span className="mobile-id">
              {user.team_id} · {user.username}
            </span>
            {info?.demo && (
              <span className="mode">
                <i />
                {info.ai_mode === "fake" ? "演示环境 · 模拟模型" : "演示环境"}
              </span>
            )}
          </div>
        </header>
        {unavailable && (
          <p role="alert" className="alert error">
            服务信息暂时不可用。请刷新后重试。
          </p>
        )}
        <section hidden={page !== "workbench"}>
          <Workbench
            session={session}
            info={info}
            onCreated={(id) => {
              setNewVersion((k) => k + 1);
              setHighlight(id);
            }}
            onInspect={(id) => {
              setHighlight(id);
              go("tickets");
            }}
          />
        </section>
        {page === "tickets" && (
          <TicketDesk
            key={newVersion}
            session={session}
            initial={highlight}
            onOpened={() => setHighlight("")}
            onNew={() => go("workbench")}
          />
        )}
        {seenLibrary && (
          <section hidden={page !== "library"}>
            <Library
              session={session}
              info={info}
              active={page === "library"}
            />
          </section>
        )}
      </main>
    </div>
  );
}
