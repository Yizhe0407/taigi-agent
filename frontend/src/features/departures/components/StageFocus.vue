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
import { stageLine, type StageLine } from "../utils/stage-line"

const props = defineProps<{
  chip: StageChip
  /** This route's row in the stop snapshot — same minutes as the list. */
  status: DepartureRouteStatus | null
  colorClass: string
  faded: boolean
}>()

defineEmits<{ select: [] }>()

// One stop per row; the column fits as many rows as its height allows, less
// one for the onward line.
const ROW_PX = 56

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

const { directions, updatedAt } = useDepartureRouteDetail(toRef(() => props.chip.route))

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

const clock = new Intl.DateTimeFormat("zh-TW", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
const ride = computed(() => {
  const r = line.value?.ride
  if (!r) return null
  return r.minutes === null
    ? { main: `坐 ${r.stops} 站到 ${r.name}`, sub: null }
    : { main: `${clock.format(updatedAt.value + r.minutes * 60_000)} 到 ${r.name}`, sub: `坐 ${r.stops} 站` }
})

type Segment = "approach" | "ride" | "plain" | "fold"

/** The rail between row `k` and the next one. */
function segment(l: StageLine, k: number): Segment {
  if (l.rows[k].kind === "gap" || l.rows[k + 1].kind === "gap") return "fold"
  if (k < l.hereRow) return "approach"
  return l.ride ? "ride" : "plain"
}

const SEGMENT_CLASS: Record<Segment, string> = {
  approach: "border-l-4 border-solid border-kiosk-line2",
  ride: "border-l-[6px] border-solid border-kiosk-ok",
  plain: "border-l-4 border-solid border-kiosk-line2",
  fold: "border-l-4 border-dotted border-kiosk-line2",
}

function nodeClass(l: StageLine, i: number, tone: "stop" | "here" | "dest"): string {
  if (tone === "here") return "w-6 h-6 bg-kiosk-accent ring-[6px] ring-kiosk-accent-soft"
  if (tone === "dest") return "w-6 h-6 bg-kiosk-ok ring-[6px] ring-kiosk-ok-soft"
  return i > l.hereRow && l.ride
    ? "w-3.5 h-3.5 bg-white border-[3px] border-kiosk-ok"
    : "w-3.5 h-3.5 bg-white border-[3px] border-kiosk-line2"
}
</script>

<template>
  <button
    class="relative flex-1 min-h-0 w-full text-left font-[inherit] bg-white rounded-[24px] border-[3px] px-7 py-6 grid grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-8 cursor-pointer transition-opacity duration-300"
    :class="[quiet ? 'border-kiosk-line2' : 'border-kiosk-accent', faded ? 'opacity-50' : '']"
    @click="$emit('select')"
  >
    <ChevronRight class="absolute top-5 right-5 size-6 text-kiosk-faded" :stroke-width="2.2" />

    <div class="min-w-0 flex flex-col justify-center gap-5">
      <span
        v-if="chip.rescued"
        class="self-start text-base font-bold px-3 py-1 rounded-full bg-kiosk-warn-soft text-kiosk-warn"
      >你是要問 {{ chip.rescued }} 嗎？</span>

      <div class="flex items-center gap-3.5 min-w-0">
        <span
          class="w-16 h-16 rounded-full text-white text-xl font-extrabold tabular-nums inline-flex items-center justify-center shrink-0"
          :class="quiet ? 'bg-kiosk-faded' : colorClass"
        >{{ chip.route }}</span>
        <span class="flex items-baseline gap-1.5 min-w-0">
          <span v-if="heading.prefix" class="text-lg text-kiosk-muted font-medium shrink-0">{{ heading.prefix }}</span>
          <span class="text-[26px] font-bold text-kiosk-ink truncate">{{ heading.destination }}</span>
        </span>
      </div>

      <Transition v-if="minutes" name="eta-flip" mode="out-in">
        <span
          :key="minutes.text"
          class="self-start px-5 py-1.5 rounded-[20px] text-5xl font-extrabold tabular-nums"
          :class="minutes.classes"
        >{{ minutes.text }}</span>
      </Transition>

      <div v-if="line?.progress || line?.vehicle" class="flex flex-col items-start gap-2">
        <span v-if="line.progress" class="text-xl font-bold text-kiosk-ink">{{ line.progress }}</span>
        <span
          v-if="line.vehicle"
          class="text-base font-mono font-bold text-kiosk-ink border-2 border-kiosk-line bg-white rounded-lg px-2.5 py-0.5 tracking-widest"
        >{{ line.vehicle }}</span>
      </div>

      <div v-if="ride" class="flex flex-wrap items-baseline gap-x-2 pt-4 border-t-2 border-kiosk-line">
        <span class="text-xl font-extrabold text-kiosk-ok">{{ ride.main }}</span>
        <span v-if="ride.sub" class="text-base font-medium text-kiosk-muted">{{ ride.sub }}</span>
      </div>
    </div>

    <div ref="track" class="min-w-0 min-h-0 flex flex-col justify-center">
      <div v-if="line" class="relative">
        <div
          v-for="(row, i) in line.rows"
          :key="i"
          class="grid grid-cols-[40px_minmax(0,1fr)] gap-3"
          :style="{ height: `${ROW_PX}px` }"
        >
          <div class="grid grid-rows-[1fr_auto_1fr] justify-items-center">
            <div class="h-full" :class="i > 0 ? SEGMENT_CLASS[segment(line, i - 1)] : ''" />
            <span v-if="row.kind === 'stop'" class="rounded-full" :class="nodeClass(line, i, row.tone)" />
            <span v-else />
            <div
              class="h-full"
              :class="i < line.rows.length - 1
                ? SEGMENT_CLASS[segment(line, i)]
                : line.onward ? 'border-l-4 border-dashed border-kiosk-line2' : ''"
            />
          </div>
          <div class="min-w-0 flex items-center gap-2.5">
            <template v-if="row.kind === 'stop'">
              <span
                class="truncate"
                :class="row.tone === 'here'
                  ? 'text-2xl font-extrabold text-kiosk-accent'
                  : row.tone === 'dest' ? 'text-2xl font-extrabold text-kiosk-ok' : 'text-xl font-medium text-kiosk-ink'"
              >{{ row.name }}</span>
              <span
                v-if="row.tone === 'here'"
                class="shrink-0 text-sm font-bold px-2.5 py-0.5 rounded-full bg-kiosk-accent-soft text-kiosk-accent"
              >本站</span>
              <span
                v-else-if="row.tone === 'dest'"
                class="shrink-0 text-sm font-bold px-2.5 py-0.5 rounded-full bg-kiosk-ok-soft text-kiosk-ok"
              >下車</span>
            </template>
            <span v-else class="text-base font-medium text-kiosk-muted">經過 {{ row.count }} 站</span>
          </div>
        </div>

        <div
          v-if="line.onward"
          class="grid grid-cols-[40px_minmax(0,1fr)] gap-3"
          :style="{ height: `${ROW_PX}px` }"
        >
          <span />
          <span class="text-base font-medium text-kiosk-muted pt-1">{{ line.onward }}</span>
        </div>

        <Transition name="bus-in" appear>
          <span
            v-if="line.bus !== null && !faded"
            class="stage-bus absolute left-5 -translate-x-1/2 -translate-y-1/2 w-9 h-9 rounded-full bg-kiosk-accent text-white inline-flex items-center justify-center"
            :class="{ 'stage-bus-at-stop': line.bus % 1 === 0 }"
            :style="{ top: `${(line.bus + 0.5) * ROW_PX}px` }"
          >
            <Bus class="size-5" :stroke-width="2.4" />
          </span>
        </Transition>
      </div>
    </div>
  </button>
</template>

<style scoped>
.stage-bus {
  transition: top 900ms ease-in-out;
  box-shadow: 0 4px 12px rgb(216 106 31 / 0.35);
}
/* Standing at a stop: a ring pulses out from the marker. */
.stage-bus-at-stop::after {
  content: "";
  position: absolute;
  inset: 0;
  border-radius: 9999px;
  border: 3px solid var(--color-kiosk-accent);
  animation: bus-pulse 1.6s ease-out infinite;
}
@keyframes bus-pulse {
  from {
    transform: scale(1);
    opacity: 0.7;
  }
  to {
    transform: scale(1.8);
    opacity: 0;
  }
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
  .stage-bus-at-stop::after {
    animation: none;
  }
}
</style>
