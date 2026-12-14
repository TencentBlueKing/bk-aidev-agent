// Pi 会把跨模型的 thinking 转成普通文本，导致旧系统指令被当作对话内容回放。
// 仅处理已结束轮次的模型输入，保留当前工具循环所需的签名和原始会话记录。
export default function register(pi) {
  pi.on("context", ({ messages }) => {
    const lastUser = messages.findLastIndex(message => message.role === "user");
    if (lastUser < 1) return { messages };

    return {
      messages: messages.flatMap((message, index) => {
        if (index >= lastUser || message.role !== "assistant" || !Array.isArray(message.content)) {
          return [message];
        }
        const content = message.content.filter(block => block.type !== "thinking");
        return content.length ? [{ ...message, content }] : [];
      }),
    };
  });
}
