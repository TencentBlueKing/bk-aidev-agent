import { readFileSync } from "node:fs"

// 单独部署 web 时也只需要本模块的清单。更新日志可能以 docs 自身的版本开头。
export function resolveSdkVersion(deps) {
  const version = deps?.["@blueking/ai-blueking"]
  const number = "(?:0|[1-9]\\d*)"
  const exact = new RegExp(`^${number}\\.${number}\\.${number}(?:-(?:alpha|beta|rc)\\.${number})?$`)
  if (typeof version !== "string" || !exact.test(version) ||
      deps["@blueking/chat-x"] !== version || deps["@blueking/chat-helper"] !== version) {
    throw new Error("[ai-blueking-docs] web/package.json 中三个 SDK 必须使用同一精确版本")
  }
  return version
}

const pkg = JSON.parse(readFileSync(new URL("../../../package.json", import.meta.url), "utf8"))
export const aiBluekingVersion = resolveSdkVersion(pkg.devDependencies)
