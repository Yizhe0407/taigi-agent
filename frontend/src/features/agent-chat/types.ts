/** PiP voice conversation phase — single source of truth, see useConversationState. */
export type ConversationState =
  | "connecting"
  | "listening"
  | "userSpeaking"
  | "processing"
  | "thinking"
  | "speaking"
  | "error"

export type PipChatMessage = {
  id: string
  role: "user" | "assistant"
  text: string
}
