const USER_WEB_API_NAME = "bk-user-web"
const USER_WEB_API_STAGE = "prod"

/** 用约定的 BK_API_URL_TMPL 拼出 display_name 组件所需的 apiBaseUrl。 */
export function buildUserDisplayApiBaseUrl(apiUrlTmpl: string): string {
  const tmpl = (apiUrlTmpl || "").trim()
  if (!tmpl) {
    return ""
  }
  const apiRoot = tmpl.replace("{api_name}", USER_WEB_API_NAME).replace(/\/+$/, "")
  return `${apiRoot}/${USER_WEB_API_STAGE}`
}
