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
    if (axios.isAxiosError(error) && error.response?.status === 401)
      unauthorized();
    // Never surface backend error bodies, tracebacks or credential-bearing details.
    return Promise.reject(
      new Error(
        axios.isAxiosError(error) && error.response?.status === 404
          ? "该服务尚未接入，请联系管理员或使用演示空间。"
          : axios.isAxiosError(error) && error.response?.status === 401
            ? "登录已过期，请重新登录。"
            : "暂时无法连接服务，请稍后重试。",
      ),
    );
  },
);
