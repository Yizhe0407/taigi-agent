<script setup lang="ts">
import { computed, ref, watch } from "vue"
import { LogOut, MessageSquareText, Route } from "@lucide/vue"

import type { TtsState } from "../composables/useTts"
import { mapConversationStateToExpression } from "../live2d/expressionStates"
import type { ConversationState } from "../types"
import Live2DAvatar from "./Live2DAvatar.vue"
import PipEndConfirmOverlay from "./PipEndConfirmOverlay.vue"
import PipIdleWarningOverlay from "./PipIdleWarningOverlay.vue"

const props = defineProps<{
  lastAgentText: string
  isSending: boolean
  conversationState: ConversationState
  ttsState: TtsState
  mouthAmplitude: number
  lastUserText?: string
  showEndConfirm: boolean
  endConfirmSecondsLeft: number
  showIdleWarning: boolean
  idleWarnSecondsLeft: number
}>()

const bubbleRef = ref<HTMLElement | null>(null)

const expressionState = computed(() => mapConversationStateToExpression(props.conversationState))

watch(
  () => props.lastAgentText,
  () => {
    if (bubbleRef.value) bubbleRef.value.scrollTop = bubbleRef.value.scrollHeight
  },
  { flush: "post" },
)

const emit = defineEmits<{
  close: []
  plan: []
  "open-chat": []
  "confirm-end": []
  "continue-conversation": []
  "dismiss-idle-warning": []
}>()

// Border + animation per conversation phase — three active states (userSpeaking /
// processing+thinking / speaking) each get a visually distinct treatment so the
// phase is legible at a glance. connecting/listening are static (no animation).
const borderClass = computed(() => {
  switch (props.conversationState) {
    case "connecting":
      return "border-[2px] border-kiosk-line2/70 shadow-[0_24px_48px_rgba(0,0,0,0.22),0_4px_12px_rgba(0,0,0,0.10)]"
    case "listening":
      return "border-[2px] border-kiosk-accent/50"
    case "userSpeaking":
      return "border-[2px] border-kiosk-warn pip-pulse-warm"
    case "processing":
    case "thinking":
      return "border-[2px] border-kiosk-accent pip-pulse-accent"
    case "speaking":
      return "border-[2px] border-kiosk-accent"
    case "error":
      // Connection dropped — static, no animation; the chip explains the exit.
      return "border-[2px] border-kiosk-err/60"
  }
})

// Short status chip text for phases that aren't otherwise self-explanatory.
// listening (idle, quiet) and speaking (Live2D mouth + subtitle bubble handle
// feedback already) intentionally show nothing here.
const statusChipText = computed(() => {
  switch (props.conversationState) {
    case "connecting": return "連線中"
    case "userSpeaking": return "我咧聽"
    case "processing": return "辨識中"
    case "error": return "連線斷去，請按結束閣開一擺"
    default: return null
  }
})
</script>

<template>
  <div
    class="w-full h-full bg-kiosk-ink rounded-[32px] overflow-hidden relative transition-[border-color] duration-300"
    :class="borderClass"
  >
    <button
      class="absolute top-4 left-4 z-[5] w-11 h-11 bg-white/20 text-white border-0 rounded-full cursor-pointer inline-flex items-center justify-center backdrop-blur-sm"
      aria-label="打字聊天"
      @click="emit('open-chat')"
    >
      <MessageSquareText class="size-5" :stroke-width="2.2" />
    </button>

    <button
      class="absolute top-4 right-4 z-[5] h-11 px-4 bg-white/20 text-white border-0 rounded-full cursor-pointer inline-flex items-center gap-1.5 backdrop-blur-sm text-base font-bold"
      aria-label="結束對話"
      @click="emit('close')"
    >
      <LogOut class="size-[18px]" :stroke-width="2.4" />
      結束對話
    </button>

    <!-- Avatar — fills entire frame, button overlays on top -->
    <div class="absolute inset-0 z-[1]">
      <Live2DAvatar
        model-src="/live2d/ai-station/AI站長.model3.json"
        fallback-src="/avatar.png"
        :mouth-amplitude="mouthAmplitude"
        :expression-state="expressionState"
      />
    </div>

    <Transition name="sheet" mode="out-in">
      <PipEndConfirmOverlay
        v-if="showEndConfirm"
        :seconds-left="endConfirmSecondsLeft"
        @end="emit('confirm-end')"
        @continue="emit('continue-conversation')"
      />

      <PipIdleWarningOverlay
        v-else-if="showIdleWarning"
        :seconds-left="idleWarnSecondsLeft"
        @dismiss="emit('dismiss-idle-warning')"
      />

      <div
        v-else
        class="absolute bottom-5 left-5 right-5 z-[2] flex items-end gap-3"
      >
        <div class="flex-1 min-w-0 flex flex-col items-center gap-1.5 pointer-events-none">
          <!-- Status chip: connecting / userSpeaking / processing / error.
               Active phases carry a small motion cue (bars / dots) so the chip
               feels alive without competing with the Live2D avatar. -->
          <div
            v-if="statusChipText"
            class="bg-white/95 backdrop-blur-md border-2 border-kiosk-ink/10 py-2.5 px-4 rounded-[18px] shadow-[0_8px_24px_rgba(0,0,0,0.15)] flex items-center justify-center gap-2.5 min-w-[120px]"
          >
            <div v-if="conversationState === 'userSpeaking'" class="flex items-center gap-[3px] h-3.5">
              <span v-for="i in 3" :key="i" class="voice-bar" :style="`animation-delay:${(i - 1) * 0.15}s`" />
            </div>
            <template v-else-if="conversationState === 'processing'">
              <span v-for="i in 3" :key="i" class="pip-dot !bg-kiosk-accent !w-1.5 !h-1.5" :style="`animation-delay:${(i - 1) * 0.18}s`" />
            </template>
            <template v-else-if="conversationState === 'connecting'">
              <span v-for="i in 3" :key="i" class="pip-dot !bg-kiosk-muted !w-1.5 !h-1.5" :style="`animation-delay:${(i - 1) * 0.18}s`" />
            </template>
            <span class="text-kiosk-ink text-base font-bold">{{ statusChipText }}</span>
          </div>

          <!-- Thinking indicator: REST text-send fallback OR voice 'thinking' phase -->
          <div
            v-else-if="(isSending || conversationState === 'thinking' || ttsState === 'loading') && !lastAgentText"
            class="bg-white/95 backdrop-blur-md border-2 border-kiosk-ink/10 py-2.5 px-4 rounded-[18px] shadow-[0_8px_24px_rgba(0,0,0,0.15)] flex items-center justify-center gap-2.5 min-w-[120px]"
          >
            <span v-for="i in 3" :key="i" class="pip-dot !bg-kiosk-accent !w-1.5 !h-1.5" :style="`animation-delay:${(i - 1) * 0.18}s`" />
            <span class="text-kiosk-ink text-base font-bold">思考中</span>
          </div>

          <!-- Single Transcript Panel -->
          <div
            v-if="lastAgentText"
            ref="bubbleRef"
            class="bg-white/95 backdrop-blur-md border-2 border-kiosk-ink/10 py-3 px-4 rounded-[18px] shadow-[0_8px_24px_rgba(0,0,0,0.15)] w-full max-h-[160px] overflow-y-auto pointer-events-auto"
          >
            <div class="text-kiosk-ink text-xl font-bold leading-[1.5] text-center">{{ lastAgentText }}</div>
          </div>
          <div
            v-else-if="lastUserText && !statusChipText"
            class="bg-white/95 backdrop-blur-md border-2 border-kiosk-ink/10 py-3 px-4 rounded-[18px] shadow-[0_8px_24px_rgba(0,0,0,0.15)] w-full max-h-[160px] overflow-y-auto pointer-events-auto"
          >
            <div class="text-kiosk-ink/70 text-xl font-bold leading-[1.5] text-center">「{{ lastUserText }}」</div>
          </div>
        </div>
        <button
          class="h-12 px-4 bg-white/95 text-kiosk-ink border-0 rounded-[16px] cursor-pointer inline-flex items-center gap-1.5 text-base font-bold shrink-0 shadow-[0_8px_24px_rgba(0,0,0,0.15)]"
          aria-label="規劃路線"
          @click="emit('plan')"
        >
          <Route class="size-5 text-kiosk-accent" :stroke-width="2.2" />
          規劃路線
        </button>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.sheet-enter-active,
.sheet-leave-active {
  transition: opacity 250ms ease-out, transform 350ms ease-out;
}
.sheet-enter-from,
.sheet-leave-to {
  opacity: 0;
  transform: translateY(40px);
}
@media (prefers-reduced-motion: reduce) {
  .sheet-enter-active,
  .sheet-leave-active {
    transition-duration: 1ms;
  }
}
</style>
