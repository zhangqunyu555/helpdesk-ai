import { useEffect, useState } from "react";
import { api } from "./api";
import type { Draft, Session } from "./api";

// Keep only an opaque operation ID. The original prompt, credentials and
// generated text never need to survive a reload to look up a committed draft.
export function draftSaveStore(user: Session["user"]) {
  // Keep earlier saved model requests recoverable after an upgrade.
  const name = "desk.generation.v1:" + user.team_id + ":" + user.id;
  return {
    read(): string | null {
      try {
        const key = sessionStorage.getItem(name);
        return key && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.test(key)
          ? key
          : null;
      } catch {
        return null;
      }
    },
    write(key: string | null) {
      try {
        if (key) sessionStorage.setItem(name, key);
        else sessionStorage.removeItem(name);
        return true;
      } catch {
        return false;
      }
    },
  };
}

export type Attempt = { id: string; version: number; key: string };
export function attemptStore(user: Session["user"]) {
  const name = "desk.confirm.v1:" + user.team_id + ":" + user.id;
  return {
    read(): Attempt | null {
      try {
        const item = JSON.parse(sessionStorage.getItem(name) || "null");
        if (
          item &&
          typeof item.id === "string" &&
          /^[\da-f]{32}$/.test(item.id) &&
          Number.isSafeInteger(item.version) &&
          item.version > 0 &&
          typeof item.key === "string" &&
          /^[\da-f-]{36}$/.test(item.key)
        )
          return { id: item.id, version: item.version, key: item.key };
      } catch {
        /* Storage may be disabled. The server list remains usable. */
      }
      return null;
    },
    write(value: Attempt | null) {
      try {
        if (value) sessionStorage.setItem(name, JSON.stringify(value));
        else sessionStorage.removeItem(name);
        return true;
      } catch {
        return false;
      }
    },
  };
}

type Card = Pick<
  Draft,
  "id" | "title" | "version" | "status" | "ticket_id" | "updated_at"
>;
type Page = { items: Card[]; next_cursor: string | null };
export function DraftBrowser({
  token,
  pick,
  close,
  busy,
}: {
  token: string;
  pick: (id: string) => void;
  close: () => void;
  busy: boolean;
}) {
  const [status, setStatus] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [page, setPage] = useState<Page>({ items: [], next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const q = new URLSearchParams({ limit: "6" });
    if (status) q.set("status", status);
    if (cursor) q.set("cursor", cursor);
    setLoading(true);
    setError("");
    api<Page>("/api/drafts?" + q, token, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setPage((prev) => {
          const items = cursor ? [...prev.items, ...data.items] : data.items;
          return {
            items: [...new Map(items.map((x) => [x.id, x])).values()],
            next_cursor: data.next_cursor,
          };
        });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [token, cursor, status, retry]);
  return (
    <section className="card draft-browser" aria-label="已保存的草稿">
      <div className="browser-head">
        <div>
          <h3>我的草稿</h3>
          <p className="footnote">
            仅本人可见，最近修改的排在前面。打开时重新核对最新版本。
          </p>
        </div>
        <div className="button-row">
          <select
            aria-label="筛选草稿状态"
            value={status}
            onChange={(e) => {
              setPage({ items: [], next_cursor: null });
              setCursor(null);
              setStatus(e.target.value);
            }}
          >
            <option value="">全部状态</option>
            <option value="editable">待确认</option>
            <option value="confirmed">已建单</option>
          </select>
          <button className="link-button" onClick={close}>
            收起列表
          </button>
        </div>
      </div>
      {page.items.map((d) => (
        <button
          className="draft-choice"
          key={d.id}
          disabled={busy}
          onClick={() => pick(d.id)}
        >
          <span
            className={
              "badge " + (d.status === "confirmed" ? "resolved" : "open")
            }
          >
            {d.status === "confirmed" ? "已建单" : "待确认"}
          </span>
          <strong>{d.title}</strong>
          <small>
            v{d.version}　
            {d.updated_at
              ? new Date(d.updated_at).toLocaleString("zh-CN", {
                  hour12: false,
                })
              : "早期草稿"}
          </small>
        </button>
      ))}
      {loading ? (
        <p role="status">正在读取…</p>
      ) : error ? (
        <p role="alert">
          {error}{" "}
          <button
            className="link-button"
            onClick={() => setRetry((n) => n + 1)}
          >
            重新读取
          </button>
        </p>
      ) : !page.items.length ? (
        <p className="footnote">暂无草稿。保存后可以在这里找回。</p>
      ) : (
        page.next_cursor && (
          <button
            className="link-button"
            onClick={() => setCursor(page.next_cursor)}
          >
            加载更多草稿
          </button>
        )
      )}
    </section>
  );
}

export function ConflictPanel({
  current,
  accept,
  close,
  busy,
}: {
  current: Draft;
  accept: () => void;
  close: () => void;
  busy: boolean;
}) {
  return (
    <section className="draft-warning" role="alert">
      <strong>
        服务器版本 {current.version} ·{" "}
        {current.status === "confirmed" ? "已经建单" : "内容已更新"}
      </strong>
      <p>
        本地文字还保留在编辑区。先复制需保留的修改，载入服务器版本后再决定是否补充。
      </p>
      <div className="remote-copy">
        <b>{current.title}</b>
        <p>{current.description}</p>
      </div>
      <div className="button-row">
        <button className="secondary" disabled={busy} onClick={accept}>
          使用服务器版本
        </button>
        <button className="link-button" disabled={busy} onClick={close}>
          保留本地文字
        </button>
      </div>
    </section>
  );
}
