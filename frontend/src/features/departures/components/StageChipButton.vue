<script setup lang="ts">
import { computed, toRef } from "vue"

import { useDepartureRouteDetail } from "../composables/useDepartureRouteDetail"
import type { StageChip } from "../composables/useStage"
import type { DepartureRouteStatus } from "../types"
import { departureMinutesLabel, splitDirectionLabel } from "../utils/departure-status"

const props = defineProps<{
  chip: StageChip
  /** Null when this direction is not in the stop snapshot (e.g. it ends here). */
  status: DepartureRouteStatus | null
  colorClass: string
  active: boolean
}>()

defineEmits<{ focus: [] }>()

// Two chips of one route differ only by direction, so the chip always names
// it; the route detail has every direction, the snapshot only those it lists.
const { directions } = useDepartureRouteDetail(toRef(() => props.chip.route))
const heading = computed(() => {
  const label = directions.value.find((d) => d.goBack === props.chip.goBack)?.label ?? props.status?.direction ?? ""
  const { prefix, destination } = splitDirectionLabel(label)
  return `${prefix ?? ""}${destination}`
})
const minutes = computed(() => (props.chip.kind === "arrivals" && props.status ? departureMinutesLabel(props.status) : null))
</script>

<template>
  <button
    class="h-14 pl-2 pr-5 rounded-full border-2 font-[inherit] cursor-pointer inline-flex items-center gap-2.5 min-w-0 transition-colors duration-200"
    :class="active ? 'bg-kiosk-accent-soft border-kiosk-accent' : 'bg-white border-kiosk-line'"
    @click="$emit('focus')"
  >
    <span
      class="h-10 min-w-10 px-2.5 rounded-full text-white text-base font-extrabold tabular-nums inline-flex items-center justify-center shrink-0"
      :class="colorClass"
    >{{ chip.route }}</span>
    <span class="text-lg font-bold text-kiosk-ink truncate">{{ heading }}</span>
    <span v-if="minutes" class="text-lg font-bold text-kiosk-muted tabular-nums shrink-0">{{ minutes }}</span>
  </button>
</template>
