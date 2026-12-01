<script setup lang="ts">
import { Bus, ChevronRight } from "@lucide/vue"
import { computed, toRef } from "vue"

import { useDepartureRouteDetail } from "../composables/useDepartureRouteDetail"
import type { ShownCard } from "../composables/useStage"
import type { DepartureRouteStatus } from "../types"
import {
  departureDisplayState,
  departureMinutesLabel,
  splitDirectionLabel,
  statusChipClasses,
} from "../utils/departure-status"
import { stageLine } from "../utils/stage-line"

const props = defineProps<{
  card: ShownCard
  /** This route's row in the stop snapshot — same minutes as the list. */
  status: DepartureRouteStatus | null
  colorClass: string
}>()

defineEmits<{ select: [] }>()

const { directions } = useDepartureRouteDetail(toRef(() => props.card.route))

const direction = computed(() => directions.value.find((d) => d.goBack === props.card.goBack) ?? null)
const heading = computed(() => splitDirectionLabel(direction.value?.label ?? props.status?.direction ?? ""))
const withBus = computed(() => props.card.kind === "arrivals")
const line = computed(() =>
  direction.value ? stageLine(direction.value.stops, direction.value.buses, props.card.destination, withBus.value) : null,
)

const running = computed(() => props.status?.section === "available")
const chip = computed(() => {
  if (!withBus.value) return { text: props.card.destination ? "有經過" : "路線", classes: "bg-kiosk-info-soft text-kiosk-info" }
  if (!props.status) return null
  return {
    text: departureMinutesLabel(props.status),
    classes: statusChipClasses(departureDisplayState(props.status)).chip,
  }
})
const quiet = computed(() => withBus.value && props.status !== null && !running.value)
</script>

<template>
  <button
    class="w-full text-left font-[inherit] bg-white rounded-[24px] px-5 py-4 flex flex-col gap-3 cursor-pointer transition-[opacity,border-color] duration-300"
    :class="[quiet ? 'border-[3px] border-kiosk-line2' : 'border-[3px] border-kiosk-accent', card.old ? 'opacity-50' : '']"
    @click="$emit('select')"
  >
    <span
      v-if="card.rescued"
      class="self-start text-sm font-bold px-3 py-1 rounded-full bg-kiosk-warn-soft text-kiosk-warn"
    >你是要問 {{ card.rescued }} 嗎？</span>

    <div class="flex items-center gap-3.5">
      <span
        class="w-14 h-14 rounded-full text-white text-lg font-extrabold tabular-nums inline-flex items-center justify-center shrink-0"
        :class="quiet ? 'bg-kiosk-faded' : colorClass"
      >{{ card.route }}</span>
      <span class="flex items-baseline gap-1.5 min-w-0">
        <span v-if="heading.prefix" class="text-base text-kiosk-muted font-medium shrink-0">{{ heading.prefix }}</span>
        <span class="text-[22px] font-bold text-kiosk-ink truncate">{{ heading.destination }}</span>
      </span>
      <Transition name="eta-flip" mode="out-in">
        <span
          v-if="chip"
          :key="chip.text"
          class="ml-auto shrink-0 py-1.5 px-3.5 rounded-full text-lg font-bold tabular-nums"
          :class="chip.classes"
        >{{ chip.text }}</span>
      </Transition>
      <ChevronRight class="size-5 text-kiosk-faded shrink-0" :stroke-width="2.2" />
    </div>

    <div v-if="line" class="relative h-12 mx-3">
      <div class="absolute left-0 right-0 top-[11px] h-1 rounded bg-kiosk-line" />
      <span
        v-for="(dot, i) in line.dots"
        :key="i"
        class="absolute top-[6px] w-3.5 h-3.5 -ml-[7px] rounded-full border-[3px]"
        :class="dot.tone === 'here'
          ? 'bg-kiosk-accent border-kiosk-accent'
          : dot.tone === 'dest' ? 'bg-kiosk-ok border-kiosk-ok' : 'bg-white border-kiosk-line2'"
        :style="{ left: `${dot.left}%` }"
      />
      <span
        v-for="label in line.labels"
        :key="label.text + label.tone"
        class="absolute top-7 text-sm font-bold whitespace-nowrap"
        :class="[
          label.tone === 'here' ? 'text-kiosk-accent' : label.tone === 'dest' ? 'text-kiosk-ok' : 'text-kiosk-muted',
          label.align === 'center' ? '-translate-x-1/2' : label.align === 'end' ? '-translate-x-full' : '',
        ]"
        :style="{ left: `${label.left}%` }"
      >{{ label.text }}</span>
      <Transition name="bus-in" appear>
        <span
          v-if="line.bus !== null && !card.old"
          class="stage-bus absolute -top-3 -translate-x-1/2 text-kiosk-accent"
          :style="{ left: `${line.bus}%` }"
        >
          <Bus class="size-6" :stroke-width="2.4" />
        </span>
      </Transition>
    </div>

    <div v-if="line" class="flex justify-between gap-3 text-sm font-medium text-kiosk-muted">
      <span>{{ line.progress }}</span>
      <span>{{ line.span }}</span>
    </div>
  </button>
</template>

<style scoped>
.stage-bus {
  transition: left 900ms ease-in-out;
}
.bus-in-enter-active {
  transition: opacity 300ms ease-out 450ms;
}
.bus-in-enter-from {
  opacity: 0;
}
.eta-flip-enter-active,
.eta-flip-leave-active {
  transition: transform 150ms ease-out, opacity 150ms ease-out;
}
.eta-flip-leave-to {
  transform: scale(1.25);
  opacity: 0;
}
.eta-flip-enter-from {
  transform: scale(0.8);
  opacity: 0;
}
@media (prefers-reduced-motion: reduce) {
  .stage-bus,
  .bus-in-enter-active,
  .eta-flip-enter-active,
  .eta-flip-leave-active {
    transition: none;
  }
}
</style>
