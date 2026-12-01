<script setup lang="ts">
import { Bus, ChevronRight } from "@lucide/vue"
import { computed, onBeforeUnmount, onMounted, ref, toRef } from "vue"

import { useDepartureRouteDetail } from "../composables/useDepartureRouteDetail"
import type { StageChip } from "../composables/useStage"
import type { DepartureRouteStatus } from "../types"
import {
  departureDisplayState,
  departureMinutesLabel,
  splitDirectionLabel,
  statusChipClasses,
} from "../utils/departure-status"
import { stageLine } from "../utils/stage-line"

const props = defineProps<{
  chip: StageChip
  /** This route's row in the stop snapshot — same minutes as the list. */
  status: DepartureRouteStatus | null
  colorClass: string
  faded: boolean
}>()

defineEmits<{ select: [] }>()

// Each stop row is this tall; the line shows as many rows as the column fits,
// less one for the onward line.
const ROW_PX = 44

const track = ref<HTMLElement | null>(null)
const maxRows = ref(0)
let observer: ResizeObserver | null = null
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    maxRows.value = Math.floor(entry.contentRect.height / ROW_PX) - 1
  })
  if (track.value) observer.observe(track.value)
})
onBeforeUnmount(() => observer?.disconnect())

const { directions } = useDepartureRouteDetail(toRef(() => props.chip.route))

const direction = computed(() => directions.value.find((d) => d.goBack === props.chip.goBack) ?? null)
const heading = computed(() => splitDirectionLabel(direction.value?.label ?? props.status?.direction ?? ""))
const withBus = computed(() => props.chip.kind === "arrivals")
const line = computed(() =>
  direction.value && maxRows.value > 0
    ? stageLine(direction.value.stops, direction.value.buses, props.chip.destination, withBus.value, maxRows.value)
    : null,
)

const minutes = computed(() => {
  if (!withBus.value) return { text: props.chip.destination ? "有經過" : "路線", classes: "bg-kiosk-info-soft text-kiosk-info" }
  if (!props.status) return null
  return {
    text: departureMinutesLabel(props.status),
    classes: statusChipClasses(departureDisplayState(props.status)).chip,
  }
})
const quiet = computed(() => withBus.value && props.status !== null && props.status.section !== "available")
</script>

<template>
  <button
    class="flex-1 min-h-0 w-full text-left font-[inherit] bg-white rounded-[24px] border-[3px] px-5 py-4 flex flex-col gap-3 cursor-pointer transition-opacity duration-300"
    :class="[quiet ? 'border-kiosk-line2' : 'border-kiosk-accent', faded ? 'opacity-50' : '']"
    @click="$emit('select')"
  >
    <span
      v-if="chip.rescued"
      class="self-start text-sm font-bold px-3 py-1 rounded-full bg-kiosk-warn-soft text-kiosk-warn"
    >你是要問 {{ chip.rescued }} 嗎？</span>

    <div class="flex items-center gap-3.5 shrink-0">
      <span
        class="w-14 h-14 rounded-full text-white text-lg font-extrabold tabular-nums inline-flex items-center justify-center shrink-0"
        :class="quiet ? 'bg-kiosk-faded' : colorClass"
      >{{ chip.route }}</span>
      <span class="flex flex-col min-w-0">
        <span class="flex items-baseline gap-1.5 min-w-0">
          <span v-if="heading.prefix" class="text-base text-kiosk-muted font-medium shrink-0">{{ heading.prefix }}</span>
          <span class="text-[22px] font-bold text-kiosk-ink truncate">{{ heading.destination }}</span>
        </span>
        <span v-if="line?.span" class="text-base font-medium text-kiosk-muted truncate">{{ line.span }}</span>
      </span>
      <ChevronRight class="ml-auto size-6 text-kiosk-faded shrink-0" :stroke-width="2.2" />
    </div>

    <div v-if="minutes" class="flex items-center gap-3 shrink-0">
      <Transition name="eta-flip" mode="out-in">
        <span :key="minutes.text" class="px-4 py-1 rounded-2xl text-3xl font-extrabold tabular-nums" :class="minutes.classes">{{ minutes.text }}</span>
      </Transition>
      <span v-if="line?.progress" class="text-lg font-bold text-kiosk-muted">{{ line.progress }}</span>
    </div>

    <div ref="track" class="relative flex-1 min-h-0">
      <div v-if="line" class="relative pl-10">
        <div
          class="absolute left-[13px] w-1 rounded bg-kiosk-line"
          :style="{ top: `${ROW_PX / 2}px`, height: `${(line.rows.length - 1) * ROW_PX}px` }"
        />
        <div
          v-for="(row, i) in line.rows"
          :key="i"
          class="relative flex items-center"
          :style="{ height: `${ROW_PX}px` }"
        >
          <template v-if="row.kind === 'stop'">
            <span
              class="absolute -left-10 ml-[8px] rounded-full border-[3px]"
              :class="row.tone === 'here'
                ? 'w-[18px] h-[18px] -translate-x-[2px] bg-kiosk-accent border-kiosk-accent'
                : row.tone === 'dest'
                  ? 'w-[18px] h-[18px] -translate-x-[2px] bg-kiosk-ok border-kiosk-ok'
                  : 'w-3.5 h-3.5 bg-white border-kiosk-line2'"
            />
            <span
              class="truncate"
              :class="row.tone === 'here'
                ? 'text-xl font-extrabold text-kiosk-accent'
                : row.tone === 'dest' ? 'text-xl font-extrabold text-kiosk-ok' : 'text-lg font-medium text-kiosk-ink'"
            >{{ row.tone === 'here' ? `本站・${row.name}` : row.name }}</span>
            <span
              v-if="row.tone === 'dest'"
              class="ml-2 shrink-0 text-sm font-bold px-2.5 py-0.5 rounded-full bg-kiosk-ok-soft text-kiosk-ok"
            >下車</span>
          </template>
          <span v-else class="text-base font-medium text-kiosk-muted">⋮ 再經過 {{ row.count }} 站</span>
        </div>
        <Transition name="bus-in" appear>
          <span
            v-if="line.bus !== null && !faded"
            class="stage-bus absolute left-[3px] -translate-y-1/2 text-kiosk-accent bg-white rounded-full p-0.5"
            :style="{ top: `${(line.bus + 0.5) * ROW_PX}px` }"
          >
            <Bus class="size-5" :stroke-width="2.4" />
          </span>
        </Transition>
        <div v-if="line.onward" class="flex items-center text-base font-medium text-kiosk-muted" :style="{ height: `${ROW_PX}px` }">↓ {{ line.onward }}</div>
      </div>
    </div>
  </button>
</template>

<style scoped>
.stage-bus {
  transition: top 900ms ease-in-out;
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
