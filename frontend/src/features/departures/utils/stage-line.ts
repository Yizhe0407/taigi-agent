import type { RouteBus, RouteStopDetail } from "../types"

/** Stops drawn on either side of this stop; the rest fold into one row. */
export const STAGE_SLOTS = 4

export type StageRow =
  | { kind: "stop"; name: string; tone: "stop" | "here" | "dest"; before: number | null }
  | { kind: "gap"; count: number }
  /** The road beyond the drawn stops, where a far-off bus is told in words. */
  | { kind: "upstream"; note: string }

export type StageLine = {
  rows: StageRow[]
  /** Row position of the approaching bus; a half step while it is between rows. */
  bus: number | null
  /** Plate of the approaching bus. */
  vehicle: string | null
  /** Where the approaching bus is, in words; "" when there is nothing to say. */
  progress: string
  /** The asked destination: how many stops away, and in how many minutes this bus gets there when known. */
  ride: { name: string; stops: number; minutes: number | null } | null
  /** Where the bus goes after the drawn stretch; the terminal is never drawn as a stop. */
  onward: string | null
}

function stop(stops: readonly RouteStopDetail[], i: number, tone: "stop" | "here" | "dest", before: number | null = null): StageRow {
  return { kind: "stop", name: stops[i].name, tone, before }
}

/**
 * An arrivals question: this stop's approach, like a Japanese bus stop's
 * approach board. The stops before this one sit in fixed slots with this stop
 * at the bottom, so only the bus moves as it comes in.
 */
function approach(stops: readonly RouteStopDetail[], here: number, at: number, arriving: boolean): Pick<StageLine, "rows" | "bus"> {
  const start = Math.max(0, here - STAGE_SLOTS)
  const lead = start > 0 ? 1 : 0
  const beyond = at >= 0 && at < start
  const note = beyond ? `${arriving ? "車子在" : "剛開過"} ${stops[at].name}` : ""
  const rows: StageRow[] = [
    ...(lead ? [{ kind: "upstream" as const, note }] : []),
    ...Array.from({ length: here - start }, (_, k) => stop(stops, start + k, "stop", here - start - k)),
    stop(stops, here, "here"),
  ]
  // A bus beyond the slots waits on the upstream row; one that just left the
  // stop before the first slot is already between that row and the slot.
  const bus = at < 0 ? null : Math.max(0, at - start + lead + (arriving ? 0 : 0.5))
  return { rows, bus }
}

/** A route question: from this stop to where the rider gets off, the middle folded. */
function ride(stops: readonly RouteStopDetail[], here: number, dest: number): StageRow[] {
  const end = dest >= 0 ? dest : stops.length - 1
  const inner = end - here - 1
  const shown = inner > STAGE_SLOTS ? STAGE_SLOTS - 1 : inner
  return [
    stop(stops, here, "here"),
    ...Array.from({ length: shown }, (_, k) => stop(stops, here + 1 + k, "stop")),
    ...(inner > shown ? [{ kind: "gap" as const, count: inner - shown }] : []),
    ...(dest >= 0 ? [stop(stops, dest, "dest")] : []),
  ]
}

/**
 * The stretch of a route a rider cares about: the approach of the bus this
 * stop's estimate names for an arrivals question, or the ride to where they
 * get off for a route question.
 */
export function stageLine(
  stops: readonly RouteStopDetail[],
  buses: readonly RouteBus[] | null,
  destination: string | null,
  withBus: boolean,
): StageLine | null {
  const here = stops.findIndex((s) => s.isCurrentStop)
  if (here < 0) return null
  const hereSeq = stops[here].seq
  const last = stops.length - 1

  const dest = destination === null ? -1 : stops.findIndex((s, i) => i > here && s.name === destination)

  // The bus drawn is the one this stop's estimate names, so the line, the
  // plate and the minutes always describe the same bus. The nearest bus by
  // position may be parked at the origin or not stopping here.
  const carId = stops[here].carId
  const approaching =
    withBus && buses && carId
      ? buses.find((bus) => bus.vehicleId === carId && (bus.seq < hereSeq || (bus.seq === hereSeq && bus.arriving)))
      : undefined
  const at = approaching ? stops.findIndex((s) => s.seq === approaching.seq) : -1
  const arriving = approaching?.arriving ?? false

  let progress = ""
  if (withBus && buses === null) progress = "車輛位置暫時查不到"
  else if (at === here) progress = "車子正在進站"
  else if (at >= 0) {
    const away = here - at
    const where = arriving ? `車子在 ${stops[at].name}` : `車子剛開過 ${stops[at].name}`
    progress = away === 1 ? `${where}，下一站就到` : `${where}，再 ${away} 站到這裡`
  }

  // The destination's estimate is for whichever bus gets there first; it
  // names that bus, so it is ours only when the plate matches.
  const trip =
    dest >= 0
      ? {
          name: stops[dest].name,
          stops: dest - here,
          minutes: approaching && stops[dest].carId === approaching.vehicleId ? stops[dest].minutes : null,
        }
      : null

  const drawn = withBus ? approach(stops, here, at, arriving) : { rows: ride(stops, here, dest), bus: null }
  // Without an asked destination the ride ends before the terminal: drawing
  // the terminal as the last dot reads as "this is where you are going".
  const onward = withBus || dest >= 0 || here === last ? null : `開往 ${stops[last].name}`

  return {
    ...drawn,
    vehicle: approaching?.vehicleId ?? null,
    progress,
    ride: trip,
    onward,
  }
}
