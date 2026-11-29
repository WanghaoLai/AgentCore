import axios from "axios";
export const dataMode =
  import.meta.env.VITE_DATA_MODE === "demo" ? "demo" : "api";
export const apiBase = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(
  /\/$/,
  "",
);
let accessToken = () => "";
let unauthorized = () => {};
export function configureAuth(
  getToken: () => string,
  onUnauthorized: () => void,
) {
  accessToken = getToken;
  unauthorized = onUnauthorized;
}
export function authorizationHeaders(): Record<string, string> {
  const token = accessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}
export function reportUnauthorized() {
  unauthorized();
}
export class HttpError extends Error {
  constructor(
    message: string,
    readonly status?: number,
    readonly code?: string,
  ) {
    super(message);
  }
}
export const http = axios.create({
  baseURL: apiBase,
  timeout: 15000,
  headers: { Accept: "application/json" },
});
http.interceptors.request.use((config) => {
  const token = accessToken();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});
http.interceptors.response.use(
  (response) => response,
  (error) => {
    if (axios.isCancel(error)) return Promise.reject(error);
    const status = axios.isAxiosError(error)
      ? error.response?.status
      : undefined;
    if (status === 401) reportUnauthorized();
    const messages: Record<string, string> = {
      credential_rejected: "服务商拒绝了 API Key，请检查密钥、地域或权限。",
      model_not_found: "服务商不支持此接口或模型不存在。",
      provider_rate_limited: "服务商请求受限，请稍后重试。",
      provider_unavailable: "服务商暂不可用，请检查服务地址或稍后重试。",
      api_key_required: "请先填写 API Key。",
      credential_unavailable:
        "已保存的密钥无法解密，请恢复平台加密密钥或更换 API Key。",
      credential_endpoint_changed:
        "服务商或地址已改变，请重新输入对应的 API Key。",
      shared_config_private_key:
        "旧共享配置请保持环境变量凭据，个人 API Key 请新增配置。",
      durable_tasks_disabled:
        "当前服务未启用持久化任务。本地开发可在 .env 中设置 DURABLE_TASKS_ENABLED=true，再用 ./start.sh 重启。",
      task_submissions_paused: "任务提交与手动重试已暂停。",
      revision_conflict: "工作空间配置已更新，请刷新后重试。",
      skill_conflict: "该技能标识已存在或被系统保留，请使用其他标识。",
      unknown_skill: "该技能不存在或尚未发布。",
      invalid_skill_name:
        "技能标识只能含小写字母、数字和单个连字符，且须以字母或数字开头和结尾。",
      incomplete_skill: "发布前请填写简介与技能正文。",
      invalid_skill: "技能内容格式无效，请检查后重试。",
      skill_too_large: "生成的技能文件超过 16 KiB，请缩短正文。",
      skill_limit: "工作空间的技能数量已达上限。",
    };
    const code = axios.isAxiosError(error)
      ? error.response?.data?.detail?.code
      : undefined;
    if (typeof code === "string" && Object.hasOwn(messages, code))
      return Promise.reject(new HttpError(messages[code], status, code));
    // Never surface backend error bodies, tracebacks or credential-bearing details.
    return Promise.reject(
      new HttpError(
        status === 404
          ? "该服务尚未接入，请联系管理员或使用演示空间。"
          : status === 401
            ? "登录已过期，请重新登录。"
            : status === 409
              ? "配置冲突或已更新，请刷新后核对再提交。"
              : "暂时无法连接服务，请稍后重试。",
        status,
      ),
    );
  },
);
