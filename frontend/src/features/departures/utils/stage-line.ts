import type { RouteBus, RouteStopDetail } from "../types"

export type StageRow =
  | { kind: "stop"; name: string; tone: "stop" | "here" | "dest" }
  | { kind: "gap"; count: number }

export type StageLine = {
  rows: StageRow[]
  /** Row position of the approaching bus; a half step while it is between stops. */
  bus: number | null
  /** Where the approaching bus is, in words; "" when there is nothing to say. */
  progress: string
  /** Where the bus goes after the drawn stretch; the terminal is never drawn as a stop. */
  onward: string | null
  /** How far the asked destination is; null when none was asked (the heading already names the terminal). */
  span: string | null
}

/**
 * Fit `inner` (stops strictly between two drawn stops) into `room` rows,
 * keeping the stops nearest `toward` and folding the rest into one gap row.
 */
function fold(inner: number[], room: number, toward: "head" | "tail"): (number | { gap: number })[] {
  if (inner.length <= room) return inner
  const keep = Math.max(0, room - 1)
  const kept = toward === "head" ? inner.slice(0, keep) : inner.slice(inner.length - keep)
  const gap = { gap: inner.length - keep }
  return toward === "head" ? [...kept, gap] : [gap, ...kept]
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

  let busIndex = -1
  let arriving = false
  if (withBus && buses) {
    const approaching = buses
      .filter((bus) => bus.seq < hereSeq || (bus.seq === hereSeq && bus.arriving))
      .sort((a, b) => b.seq - a.seq)[0]
    if (approaching) {
      busIndex = stops.findIndex((stop) => stop.seq === approaching.seq)
      arriving = approaching.arriving
    }
  }
  const start = busIndex >= 0 ? busIndex : here

  // Without an asked destination the line ends before the terminal: drawing
  // the terminal as the last dot reads as "this is where you are going".
  const before = range(start + 1, here)
  const after = range(here + 1, dest >= 0 ? dest : last)
  const fixed = (start < here ? 1 : 0) + 1 + (dest >= 0 ? 1 : 0)
  const room = Math.max(0, maxRows - fixed)
  const share = Math.ceil(room / 2)
  const roomBefore = Math.min(before.length, Math.max(share, room - after.length))
  const roomAfter = room - roomBefore

  const order = [
    ...(start < here ? [start] : []),
    ...fold(before, roomBefore, "tail"),
    here,
    ...fold(after, roomAfter, "head"),
    ...(dest >= 0 ? [dest] : []),
  ]
  const rows: StageRow[] = order.map((entry) =>
    typeof entry === "number"
      ? { kind: "stop", name: stops[entry].name, tone: entry === here ? "here" : entry === dest ? "dest" : "stop" }
      : { kind: "gap", count: entry.gap },
  )

  let progress = ""
  if (withBus && buses === null) progress = "車輛位置暫時查不到"
  else if (busIndex >= 0) {
    const away = here - busIndex
    progress = away === 0 ? "進站中" : `公車在前 ${away} 站`
  }

  const terminal = stops[last].name
  const onward = dest === last ? null : dest >= 0 ? `繼續開往 ${terminal}` : `開往 ${terminal}`

  return {
    rows,
    bus: busIndex >= 0 ? (arriving ? 0 : 0.5) : null,
    progress,
    onward,
    span: dest >= 0 ? `本站 → ${stops[dest].name} · ${dest - here} 站` : null,
  }
}
