<script setup lang="ts">
import { Bus, ChevronRight } from "@lucide/vue"
import { computed, toRef } from "vue"

import { useDepartureRouteDetail } from "../composables/useDepartureRouteDetail"
import type { StageChip } from "../composables/useStage"
import type { RouteColorToken } from "@/lib/route-colors"
import type { DepartureRouteStatus } from "../types"
import {
  departureDisplayState,
  departureMinutesLabel,
  splitDirectionLabel,
  statusChipClasses,
} from "../utils/departure-status"
import { stageLine, type StageLine, type StageRow } from "../utils/stage-line"

const props = defineProps<{
  chip: StageChip
  /** This route's row in the stop snapshot — same minutes as the list. */
  status: DepartureRouteStatus | null
  color: Pick<RouteColorToken, "bgClass" | "borderClass" | "textClass">
  faded: boolean
}>()

defineEmits<{ select: [] }>()

// Stop rows share the column's height, up to this tall each; a folded
// stretch is no stop, so it only takes a short row.
const ROW_MAX_PX = 96
const FOLD_PX = 48

const { directions, updatedAt } = useDepartureRouteDetail(toRef(() => props.chip.route))

const direction = computed(() => directions.value.find((d) => d.goBack === props.chip.goBack) ?? null)
const heading = computed(() => splitDirectionLabel(direction.value?.label ?? props.status?.direction ?? ""))
const withBus = computed(() => props.chip.kind === "arrivals")
const line = computed(() =>
  direction.value
    ? stageLine(direction.value.stops, direction.value.buses, props.chip.destination, withBus.value)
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

const shape = computed(() => {
  const rows = line.value?.rows ?? []
  const stops = rows.filter((row) => row.kind === "stop").length
  const folds = rows.length - stops
  return {
    stops,
    folds,
    template: rows.map((row) => (row.kind === "stop" ? "minmax(0, 1fr)" : `${FOLD_PX}px`)).join(" "),
    maxHeight: `${stops * ROW_MAX_PX + folds * FOLD_PX}px`,
  }
})

/** How far down the column a row position is; a half step lands on the edge between two rows. */
function offset(l: StageLine, at: number): string {
  const { stops, folds } = shape.value
  let stopRows = 0
  let foldRows = 0
  const row = Math.floor(at)
  l.rows.slice(0, row).forEach((r) => (r.kind === "stop" ? stopRows++ : foldRows++))
  const within = at - row + 0.5
  if (l.rows[row].kind === "stop") stopRows += within
  else foldRows += within
  return `calc((100% - ${folds * FOLD_PX}px) * ${stopRows / stops} + ${foldRows * FOLD_PX}px)`
}

// The same drawing as the route detail's stop timeline: a rail and rings in
// the route's colour, this stop in the kiosk accent. Each row draws its own
// half of the rail, so only a folded row is dotted.
function rail(row: StageRow): string {
  return row.kind === "stop" ? `w-[3px] rounded ${props.color.bgClass}` : `border-l-[3px] border-dotted ${props.color.borderClass}`
}

function node(tone: "stop" | "here" | "dest"): string {
  if (tone === "here") return "w-[22px] h-[22px] border-kiosk-accent bg-kiosk-accent shadow-[0_0_0_6px_var(--color-kiosk-accent-soft)]"
  if (tone === "dest") return `w-[22px] h-[22px] ${props.color.borderClass} ${props.color.bgClass}`
  return `w-[18px] h-[18px] bg-white ${props.color.borderClass}`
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
          class="h-16 min-w-16 px-3 rounded-full text-white text-xl font-extrabold tabular-nums inline-flex items-center justify-center shrink-0"
          :class="quiet ? 'bg-kiosk-faded' : color.bgClass"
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
        <span class="text-xl font-extrabold text-kiosk-ink">{{ ride.main }}</span>
        <span v-if="ride.sub" class="text-base font-medium text-kiosk-muted">{{ ride.sub }}</span>
      </div>
    </div>

    <div v-if="line" class="min-w-0 min-h-0 flex flex-col justify-center">
      <div
        class="relative flex-1 min-h-0 grid"
        :style="{
          gridTemplateRows: shape.template,
          maxHeight: shape.maxHeight,
        }"
      >
        <div
          v-for="(row, i) in line.rows"
          :key="i"
          class="grid grid-cols-[40px_minmax(0,1fr)] gap-3"
        >
          <div class="grid grid-rows-[1fr_auto_1fr] justify-items-center">
            <div class="h-full" :class="i > 0 || row.kind !== 'stop' ? rail(row) : ''" />
            <span v-if="row.kind === 'stop'" class="rounded-full border-[3px]" :class="node(row.tone)" />
            <span v-else />
            <div
              class="h-full"
              :class="i < line.rows.length - 1 || row.kind !== 'stop'
                ? rail(row)
                : line.onward ? 'border-l-[3px] border-dashed border-kiosk-line2' : ''"
            />
          </div>
          <div class="min-w-0 flex items-center gap-2.5">
            <template v-if="row.kind === 'stop'">
              <span
                class="truncate"
                :class="row.tone === 'here'
                  ? 'text-2xl font-extrabold text-kiosk-accent'
                  : row.tone === 'dest' ? 'text-2xl font-extrabold text-kiosk-ink' : 'text-xl font-bold text-kiosk-ink'"
              >{{ row.name }}</span>
              <span
                v-if="row.tone === 'here'"
                class="shrink-0 inline-flex items-center gap-1.5 py-[5px] px-[11px] bg-kiosk-accent-soft text-kiosk-accent rounded-full text-xs font-bold"
              >
                <span class="w-[7px] h-[7px] rounded-full bg-kiosk-accent" />
                本站
              </span>
              <span
                v-else-if="row.tone === 'dest'"
                class="shrink-0 text-xs font-bold text-white bg-kiosk-ink px-2.5 py-[3px] rounded-full tracking-[0.05em]"
              >下車</span>
              <span v-else-if="row.before !== null" class="shrink-0 text-base font-medium text-kiosk-muted">{{ row.before }} 站前</span>
            </template>
            <span v-else-if="row.kind === 'gap'" class="text-base font-medium text-kiosk-muted">經過 {{ row.count }} 站</span>
            <span v-else class="text-lg font-bold text-kiosk-ink truncate">{{ row.note }}</span>
          </div>
        </div>

        <Transition name="bus-in" appear>
          <span
            v-if="line.bus !== null && !faded"
            class="stage-bus absolute left-5 -translate-x-1/2 -translate-y-1/2 w-9 h-9 rounded-full border-2 bg-white inline-flex items-center justify-center"
            :class="[color.borderClass, color.textClass]"
            :style="{ top: offset(line, line.bus) }"
          >
            <Bus class="size-5" :stroke-width="2.4" />
          </span>
        </Transition>
      </div>

      <span v-if="line.onward" class="pl-[52px] pt-2 text-base font-medium text-kiosk-muted">{{ line.onward }}</span>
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
