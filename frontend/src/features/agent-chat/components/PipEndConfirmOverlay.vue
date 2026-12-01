<script setup lang="ts">
import { END_CONFIRM_COUNTDOWN_S } from "../composables/usePipEndConfirm"

defineProps<{ secondsLeft: number }>()

defineEmits<{
  end: []
  continue: []
}>()
</script>

<template>
  <div class="absolute inset-x-5 bottom-5 z-[4] bg-white rounded-[24px] p-6 flex flex-col gap-4 shadow-[0_16px_40px_rgba(0,0,0,0.25)]">
    <div class="text-kiosk-ink text-2xl font-bold leading-[1.4]">對話結束囉，猶有問題無？</div>
    <div class="flex items-center gap-3">
      <div class="flex-1 h-2 rounded-full bg-kiosk-dim overflow-hidden">
        <div
          class="h-full bg-kiosk-warn rounded-full transition-[width] duration-1000 ease-linear"
          :style="{ width: `${(secondsLeft / END_CONFIRM_COUNTDOWN_S) * 100}%` }"
        />
      </div>
      <span class="text-kiosk-muted text-base font-medium tabular-nums shrink-0">{{ secondsLeft }} 秒後自動結束</span>
    </div>
    <div class="flex gap-3">
      <button
        class="flex-1 h-14 bg-kiosk-soft text-kiosk-ink border-2 border-kiosk-line rounded-[16px] text-lg font-bold cursor-pointer font-[inherit]"
        @click="$emit('continue')"
      >
        閣繼續問
      </button>
      <button
        class="flex-1 h-14 bg-kiosk-accent text-white border-0 rounded-[16px] text-lg font-bold cursor-pointer font-[inherit]"
        @click="$emit('end')"
      >
        結束
      </button>
    </div>
  </div>
</template>
