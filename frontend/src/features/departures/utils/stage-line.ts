import type { RouteBus, RouteStopDetail } from "../types"

export type StageRow =
  | { kind: "stop"; name: string; tone: "stop" | "here" | "dest" }
  | { kind: "gap"; count: number }

export type StageLine = {
  rows: StageRow[]
  /** Row of this stop; rows before it are the bus's approach, rows after it the ride. */
  hereRow: number
  /** Row position of the approaching bus; a half step while it is between stops. */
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

/** Keep the `keep` stops of `inner` nearest this stop and fold the rest into one gap row. */
function fold(inner: number[], keep: number, toward: "head" | "tail"): (number | { gap: number })[] {
  if (inner.length <= keep) return inner
  const kept = toward === "head" ? inner.slice(0, keep) : inner.slice(inner.length - keep)
  const gap = { gap: inner.length - keep }
  return toward === "head" ? [...kept, gap] : [gap, ...kept]
}

/**
 * How many stops to keep on each side of this stop within `room` rows: the
 * stops nearest this stop win, the road ahead first, and a folded side
 * spends one row on its gap.
 */
function share(before: number, after: number, room: number): [number, number] {
  const used = (b: number, a: number) => b + a + (b < before ? 1 : 0) + (a < after ? 1 : 0)
  let b = 0
  let a = 0
  for (;;) {
    const moreAfter = a < after && used(b, a + 1) <= room
    const moreBefore = b < before && used(b + 1, a) <= room
    if (moreAfter && (a <= b || !moreBefore)) a++
    else if (moreBefore) b++
    else return [b, a]
  }
}

function range(from: number, to: number): number[] {
  return Array.from({ length: Math.max(0, to - from) }, (_, i) => from + i)
}

/**
 * The stretch of a route a rider cares about, one stop per row: from the
 * approaching bus through this stop to where they get off, folded to `maxRows`.
 */
export function stageLine(
  stops: readonly RouteStopDetail[],
  buses: readonly RouteBus[] | null,
  destination: string | null,
  withBus: boolean,
  maxRows: number,
): StageLine | null {
  const here = stops.findIndex((stop) => stop.isCurrentStop)
  if (here < 0) return null
  const hereSeq = stops[here].seq
  const last = stops.length - 1

  const dest = destination === null ? -1 : stops.findIndex((stop, i) => i > here && stop.name === destination)

  // The bus drawn is the one this stop's estimate names, so the line, the
  // plate and the minutes always describe the same bus. The nearest bus by
  // position may be parked at the origin or not stopping here.
  const carId = stops[here].carId
  const approaching =
    withBus && buses && carId
      ? buses.find(
          (bus) => bus.vehicleId === carId && (bus.seq < hereSeq || (bus.seq === hereSeq && bus.arriving)),
        )
      : undefined
  const busIndex = approaching ? stops.findIndex((stop) => stop.seq === approaching.seq) : -1
  const arriving = approaching?.arriving ?? false

  const start = busIndex >= 0 ? busIndex : here

  // Without an asked destination the line ends before the terminal: drawing
  // the terminal as the last dot reads as "this is where you are going".
  const before = range(start + 1, here)
  const after = range(here + 1, dest >= 0 ? dest : last)
  const fixed = (start < here ? 1 : 0) + 1 + (dest >= 0 ? 1 : 0)
  const [keepBefore, keepAfter] = share(before.length, after.length, maxRows - fixed)

  const order = [
    ...(start < here ? [start] : []),
    ...fold(before, keepBefore, "tail"),
    here,
    ...fold(after, keepAfter, "head"),
    ...(dest >= 0 ? [dest] : []),
  ]
  const rows: StageRow[] = order.map((entry) =>
    typeof entry === "number"
      ? { kind: "stop", name: stops[entry].name, tone: entry === here ? "here" : entry === dest ? "dest" : "stop" }
      : { kind: "gap", count: entry.gap },
  )

  let progress = ""
  if (withBus && buses === null) progress = "車輛位置暫時查不到"
  else if (busIndex === here) progress = "車子正在進站"
  else if (busIndex >= 0) {
    const away = here - busIndex
    const at = arriving ? `車子在 ${stops[busIndex].name}` : `車子剛開過 ${stops[busIndex].name}`
    progress = away === 1 ? `${at}，下一站就到` : `${at}，再 ${away} 站到這裡`
  }

  // The destination's estimate is for whichever bus gets there first; it
  // names that bus, so it is ours only when the plate matches.
  const ride =
    dest >= 0
      ? {
          name: stops[dest].name,
          stops: dest - here,
          minutes: approaching && stops[dest].carId === approaching.vehicleId ? stops[dest].minutes : null,
        }
      : null

  const terminal = stops[last].name
  const onward = dest === last || here === last ? null : dest >= 0 ? `繼續開往 ${terminal}` : `開往 ${terminal}`

  return {
    rows,
    hereRow: order.indexOf(here),
    bus: busIndex >= 0 ? (arriving ? 0 : 0.5) : null,
    vehicle: approaching?.vehicleId ?? null,
    progress,
    ride,
    onward,
  }
}
