import { useEffect, useState } from "react";
import { api, jsonBody } from "./api";
import { ErrorBox, useTask } from "./ui";

type Slot<T> = {
  value: T | null;
  expires_at: number | null;
  revision: string;
};
type Profile = { device: string; area: string | null };
type Snapshot = {
  profile: Slot<Profile>;
  context: Slot<string[]>;
};
type Repair = {
  ticket_id: string;
  title: string;
  version: number;
  note: string;
};
export type Choice = {
  profile_revision?: string;
  keep_revision?: string;
  resume_revision?: string;
};
const until = (ts: number | null) =>
  ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "";

export function MemoryPanel({
  token,
  locked,
  canGenerate,
  editing,
  selected,
  choose,
  inspect,
  refresh,
}: {
  token: string;
  locked: boolean;
  canGenerate: boolean;
  editing: boolean;
  selected: Choice;
  choose: (choice: Choice) => void;
  inspect: (id: string) => void;
  refresh: number;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Snapshot | null>(null);
  const [device, setDevice] = useState("");
  const [area, setArea] = useState("");
  const [days, setDays] = useState(7);
  const [agreed, consent] = useState(false);
  const [notice, notify] = useState("");
  const [history, setHistory] = useState<Repair[] | null>(null);
  const [reading, setReading] = useState(false);
  const [readError, setReadError] = useState("");
  const [tick, reload] = useState(0);
  const task = useTask();
  const busy = locked || task.busy || reading;
  function replace(snapshot: Snapshot | null) {
    setData(snapshot);
    setDevice(snapshot?.profile.value?.device || "");
    setArea(snapshot?.profile.value?.area || "");
    consent(false);
    setHistory(null);
    choose({});
  }
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setReading(true);
    setReadError("");
    replace(null);
    api<Snapshot>("/api/memory", token, { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) replace(value);
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setReadError("读取记忆失败，仍可以直接报修。");
      })
      .finally(() => {
        if (!controller.signal.aborted) setReading(false);
      });
    return () => controller.abort();
  }, [token, open, refresh, tick]);
  useEffect(() => {
    if (!open || !data) return;
    const times = [data.profile.expires_at, data.context.expires_at].filter(
      (t): t is number => t !== null,
    );
    if (!times.length) return;
    const ms = Math.min(...times) * 1000 - Date.now();
    // A local clock ahead of the server must not trigger a request loop.
    const expiry = window.setTimeout(
      () => {
        reload((i) => i + 1);
        notify("已重新核对记忆有效期。");
      },
      Math.max(3000, Math.min(86400000, ms + 100)),
    );
    return () => window.clearTimeout(expiry);
  }, [data, open]);

  async function save() {
    if (!data || !agreed) return;
    notify("");
    const profile = await api<Slot<Profile>>("/api/memory/profile", token, {
      method: "PUT",
      body: jsonBody({
        device: device.trim(),
        area: area.trim() || null,
        days,
        consent: agreed,
        expected_revision: data.profile.revision,
      }),
    });
    replace({ ...data, profile });
    notify("已保存常用设备。每次使用前请勾选确认。");
  }
  async function forget(kind: keyof Snapshot) {
    if (!data) return;
    notify("");
    const row = await api<Slot<never>>(
      "/api/memory/" + kind + "?expected_revision=" + data[kind].revision,
      token,
      { method: "DELETE" },
    );
    replace({ ...data, [kind]: row });
    notify(kind === "profile" ? "已清除常用设备。" : "已清除暂存描述。");
  }
  async function recall() {
    setHistory(null);
    const result = await api<{ items: Repair[] }>(
      "/api/memory/repairs",
      token,
      { method: "POST", body: jsonBody({ device: device.trim() }) },
    );
    setHistory(result.items);
  }
  const saved = data?.profile.value;
  return (
    <details
      className="memory-panel"
      open={open}
      onToggle={(e) => {
        const next = e.currentTarget.open;
        setOpen(next);
        if (!next) {
          replace(null);
          notify("");
        }
      }}
    >
      <summary>
        我的报修记忆{" "}
        <span>
          {Object.values(selected).some(Boolean)
            ? "已勾选 · 仅本次起草"
            : "可选"}
        </span>
      </summary>
      <div className="memory-body">
        <div className="memory-top">
          <b>仅自己可见 · 当前团队</b>
          <button
            className="link-button"
            disabled={busy}
            onClick={() => {
              notify("");
              reload((i) => i + 1);
            }}
          >
            刷新记忆
          </button>
        </div>
        <p className="footnote">
          勾选的内容会随本次描述交给助手，可能写入草稿。清除记忆不会改动已有草稿或工单。请勿填写密码或个人信息。
        </p>
        {reading && <p role="status">正在读取…</p>}
        <ErrorBox error={readError || task.error} />
        {notice && (
          <p className="memory-notice" role="status">
            {notice}
          </p>
        )}
        {data && (
          <>
            {data.context.value ? (
              <div className="memory-pending">
                <strong>待补充的描述</strong>
                {data.context.value.map((text, i) => (
                  <p key={i}>{text}</p>
                ))}
                <small>有效至 {until(data.context.expires_at)}</small>
                {canGenerate && !editing && (
                  <label className="memory-check">
                    <input
                      type="checkbox"
                      disabled={busy}
                      checked={!!selected.resume_revision}
                      onChange={(e) =>
                        choose({
                          ...selected,
                          resume_revision: e.target.checked
                            ? data.context.revision
                            : undefined,
                        })
                      }
                    />
                    继续上次报修，本次只填补充内容
                  </label>
                )}
                <button
                  className="link-button"
                  disabled={busy}
                  onClick={() => void task.run(() => forget("context"))}
                >
                  清除暂存描述
                </button>
              </div>
            ) : (
              canGenerate &&
              !editing && (
                <label className="memory-check">
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={!!selected.keep_revision}
                    onChange={(e) =>
                      choose({
                        ...selected,
                        keep_revision: e.target.checked
                          ? data.context.revision
                          : undefined,
                      })
                    }
                  />
                  暂存需要追问的描述，最多 30 分钟
                </label>
              )
            )}
            {saved && (
              <div className="memory-saved">
                <b>
                  {saved.device}
                  {saved.area && " · " + saved.area}
                </b>
                <small>有效至 {until(data.profile.expires_at)}</small>
                {canGenerate && (
                  <label className="memory-check">
                    <input
                      type="checkbox"
                      disabled={busy}
                      checked={!!selected.profile_revision}
                      onChange={(e) =>
                        choose({
                          ...selected,
                          profile_revision: e.target.checked
                            ? data.profile.revision
                            : undefined,
                        })
                      }
                    />
                    本次使用常用设备{saved.area && "和区域"}
                  </label>
                )}
                <button
                  className="link-button"
                  disabled={busy}
                  onClick={() => void task.run(() => forget("profile"))}
                >
                  忘记常用设备
                </button>
              </div>
            )}
            <div className="memory-fields">
              <label>
                设备代号
                <input
                  autoComplete="off"
                  maxLength={24}
                  placeholder="AP-34"
                  value={device}
                  disabled={busy}
                  onChange={(e) => {
                    setDevice(e.target.value);
                    setHistory(null);
                    consent(false);
                  }}
                />
              </label>
              <label>
                区域代号（选填）
                <input
                  autoComplete="off"
                  maxLength={12}
                  placeholder="A203"
                  value={area}
                  disabled={busy}
                  onChange={(e) => {
                    setArea(e.target.value);
                    consent(false);
                  }}
                />
              </label>
            </div>
            <p className="footnote">
              设备代号需含字母和数字，可用短横线。区域支持英文和数字。
            </p>
            <div className="memory-consent">
              <label className="memory-check">
                <input
                  type="checkbox"
                  disabled={busy}
                  checked={agreed}
                  onChange={(e) => consent(e.target.checked)}
                />
                同意保存以上代号
              </label>
              <select
                aria-label="保存时间"
                disabled={busy}
                value={days}
                onChange={(e) => {
                  setDays(Number(e.target.value));
                  consent(false);
                }}
              >
                {[7, 30, 90].map((d) => (
                  <option key={d} value={d}>
                    {d} 天
                  </option>
                ))}
              </select>
            </div>
            <div className="button-row">
              <button
                className="secondary"
                disabled={busy || !device.trim() || !agreed}
                onClick={() => void task.run(save)}
              >
                {saved ? "更新常用设备" : "保存常用设备"}
              </button>
              <button
                className="link-button"
                disabled={busy || !device.trim()}
                onClick={() => void task.run(recall)}
              >
                查同设备维修记录
              </button>
            </div>
            <p className="footnote">
              查找个人最近 100
              张已解决工单中的同设备记录，只供核对，助手不会自动读取处理说明。
            </p>
            {history?.length === 0 && (
              <p role="status">未找到相同代号的个人维修记录。</p>
            )}
            {history?.map((item) => (
              <article key={item.ticket_id} className="memory-saved">
                <b>
                  {item.title} · 第 {item.version} 版
                </b>
                <p>{item.note}</p>
                <button
                  className="link-button"
                  onClick={() => inspect(item.ticket_id)}
                >
                  打开历史工单
                </button>
              </article>
            ))}
          </>
        )}
      </div>
    </details>
  );
}
