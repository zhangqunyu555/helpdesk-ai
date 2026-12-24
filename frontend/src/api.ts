export type User = {
  id: string;
  username: string;
  team_id: string;
  role: string;
};
export type Session = { access_token: string; user: User };
export type Ticket = {
  id: string;
  team_id: string;
  requester_id: string;
  assignee_id: string | null;
  title: string;
  description: string;
  status: "open" | "in_progress" | "resolved";
  version: number;
  created_at: string;
};
export type Draft = {
  id: string;
  title: string;
  description: string;
  version: number;
  status: "editable" | "confirmed";
  updated_at: string;
  ticket_id: string | null;
};
export type Source = {
  type: string;
  id: string;
  title?: string;
  version?: number;
  excerpt?: string;
  retrieval?: string;
  matched_terms?: string[];
  excerpt_start?: number;
  excerpt_end?: number;
};
export type Citation = {
  source_type: string;
  source_id: string;
  version: number | null;
  quote: string;
};
export type AIResult = {
  saved_version?: number;
  blocking_issues?: string[];
  memory?: {
    profile_used: boolean;
    resumed: boolean;
    context_revision: string | null;
  } | null;
  mode: string;
  strategy: string;
  answer: string;
  draft: Draft | null;
  sources: Source[];
  citations: Citation[];
  trace: unknown[];
  usage: {
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
  } | null;
  metrics: {
    elapsed_ms: number;
    model_calls: number | null;
    tool_calls: number | null;
  };
};
export type Document = {
  id: string;
  title: string;
  text: string;
  version: number;
  is_current?: boolean;
};
export type Job = {
  id: string;
  doc_id: string;
  doc_version: number;
  title: string;
  status: string;
  attempts: number;
  error_code: string | null;
};
export type Info = {
  ai_mode: string;
  strategies?: string[];
  demo: boolean;
  database?: string;
  model?: string | null;
  redis?: boolean;
  mq?: boolean;
  local_worker?: boolean;
  version: string;
};

const messages: Record<string, string> = {
  LOGIN_THROTTLED: "登录过于频繁，请稍等一分钟再试。",
  LOGIN_SERVICE_UNAVAILABLE: "登录服务暂时不可用，请稍后重试。",
  STORE_UNAVAILABLE: "数据服务暂时不可用，请稍后核对保存结果。",
  MEMORY_DEVICE_CONFLICT:
    "本次描述含其他设备代号。请核实代号或取消使用常用设备后再生成。",
  MEMORY_CHANGED: "记忆已更新或过期。请刷新记忆并核对内容，本次未保存。",
  MEMORY_CONTEXT_LIMIT:
    "暂存报修最多五轮，连同设备信息共 8000 字。请精简内容或开始新的报修。",
  MEMORY_CONTEXT_REQUIRES_NEW_DRAFT: "请先新建草稿再续写暂存描述。",
  AI_DISABLED: "智能起草已关闭，仍可查手册并手动填写。",
  AI_CLUSTER_BUSY: "当前模型请求已满，请稍后重试。仍可查手册或手动报修。",
  AI_QUOTA_EXCEEDED: "本分钟的生成次数已用完，请稍后重试。",
  INVALID_INPUT: "请核对输入内容及长度后重试。",
  NOT_ASSIGNEE: "只有当前处理人能解决或退回此工单。",
  NOTE_REQUIRED: "请先填写处理说明。",
  TICKET_NOT_FOUND: "工单不存在或你无权访问。",
  AI_SOURCE_CHANGED:
    "引用内容已更新或不可见。请重新生成草稿，或核实并修改内容后另存为人工版本。",
  ai_invalid_citation: "未能核对模型引用的原句。本次未保存，请重新查阅手册。",
  INTERNAL_ERROR: "服务暂时出错，请稍后核对处理结果。",
  UNAUTHENTICATED: "登录已失效，请退出后重新登录。",
  INVALID_CREDENTIALS: "账号或密码不正确。",
  VERSION_CONFLICT: "内容已被更新，请重新加载最新版本后再操作。",
  DRAFT_ALREADY_CONFIRMED: "此草稿已经确认，不能继续修改。",
  IDEMPOTENCY_KEY_REUSED: "该请求标识已用于不同内容，请刷新当前草稿。",
  AGENT_REQUIRED: "此功能仅对处理人员开放。",
  DOCUMENT_NOT_FOUND: "未找到可更新的本团队资料，请核对资料 ID。",
  ai_timeout: "生成超时，已结束本次等待，请稍后重试。",
  GUARDED_REQUIRED: "服务端已启用受控起草，请刷新页面再试。",
  ai_invalid_plan: "助手两次都没有返回有效格式。请补充现场信息或手动填写草稿。",
  ai_generation_failed: "模型调用失败，请检查服务端配置后重试。",
  AI_SCOPE_CHANGED: "团队或角色已变化，本轮结果已停止返回，请重新登录后重试。",
  DRAFT_NOT_FOUND: "这份草稿不可见或已不存在，请回到我的草稿重新选择。",
  SEARCH_QUEUE_FULL: "检索排队人数较多，请稍后重试。",
  SEARCH_QUEUE_TIMEOUT: "检索等待超时，请稍后重试。",
  SEARCH_TOO_BROAD: "匹配内容太多，请补充设备型号或错误码。",
  SOURCE_CHANGED: "手册刚刚换版，请重新检索。",
  QUEUE_COUNTS_OUT_OF_SYNC: "汇总数据需要核对，请联系管理员。",
  AI_QUEUE_TIMEOUT: "等待模型处理超时，请稍后重试或手动填写。",
  QUOTA_SERVICE_UNAVAILABLE: "额度服务暂不可用，仍可手动填写和检索手册。",
  draft_description_too_long: "合并后的草稿超过 8000 字，请精简后再试。",
  GENERATION_IN_PROGRESS: "同一次起草仍在处理，请稍后核对结果。",
  DRAFT_RECEIPT_NOT_FOUND: "暂未查到保存回执，请稍后再查。",
  AI_QUEUE_FULL: "当前请求较多，队列已满，请稍后重试。",
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly requestId?: string,
  ) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  token?: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new Error("网络连接中断。请先核对已保存的记录。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    const reason =
      typeof detail === "string"
        ? messages[detail] || detail
        : Array.isArray(detail)
          ? detail
              .map(
                (item: { loc?: string[]; msg?: string }) =>
                  `${item.loc?.slice(1).join(".") || "输入"}：${item.msg}`,
              )
              .join("；")
          : `请求失败（HTTP ${response.status}）`;
    throw new ApiError(
      reason +
        (response.status >= 500 && response.headers.has("x-request-id")
          ? " 请求编号 " + response.headers.get("x-request-id")
          : ""),
      response.status,
      typeof detail === "string" ? detail : "",
      response.headers.get("x-request-id") || undefined,
    );
  }
  if (data === null)
    throw new Error("服务器响应未读取完整，请先核对保存结果。");
  return data as T;
}

export const jsonBody = (data: unknown) => JSON.stringify(data);
export const statusName: Record<string, string> = {
  open: "待处理",
  in_progress: "处理中",
  resolved: "已解决",
  queued: "等待处理",
  completed: "已发布",
  superseded: "被新版本替代",
  failed: "处理失败",
  awaiting_review: "等待审批",
  approved: "审批通过",
  rejected: "已拒绝",
};
