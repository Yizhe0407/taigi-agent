import type { RouteBus, RouteStopDetail } from "../types"

export type LineLabel = {
  left: number
  text: string
  tone: "muted" | "here" | "dest"
  align: "start" | "center" | "end"
}

export type StageLine = {
  dots: { left: number; tone: "stop" | "here" | "dest" }[]
  labels: LineLabel[]
  /** Percent along the line; between two dots while the bus is on the road. */
  bus: number | null
  /** Where the approaching bus is, in words; "" when there is nothing to say. */
  progress: string
  span: string
}

// Closer than this (in % of the line) and two labels overlap.
const LABEL_GAP = 18

/**
 * The stretch of a route a rider cares about: from the approaching bus (or a
 * couple of stops back) through this stop to where they get off.
 */
export function stageLine(
  stops: readonly RouteStopDetail[],
  buses: readonly RouteBus[] | null,
  destination: string | null,
  withBus: boolean,
): StageLine | null {
  const here = stops.findIndex((stop) => stop.isCurrentStop)
  if (here < 0) return null
  const hereSeq = stops[here].seq

  const dest = destination === null ? -1 : stops.findIndex((stop, i) => i > here && stop.name === destination)
  const end = dest >= 0 ? dest : stops.length - 1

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

  const start = !withBus ? here : busIndex >= 0 ? Math.min(busIndex, here) : Math.max(0, here - 2)
  const at = (i: number) => (end === start ? 50 : ((i - start) / (end - start)) * 100)

  const dots = stops.slice(start, end + 1).map((_, offset) => {
    const i = start + offset
    return { left: at(i), tone: i === here ? ("here" as const) : i === dest ? ("dest" as const) : ("stop" as const) }
  })

  const labels: LineLabel[] = [{ left: at(here), text: "本站", tone: "here", align: here === start ? "start" : "center" }]
  labels.push({ left: at(end), text: stops[end].name, tone: dest >= 0 ? "dest" : "muted", align: "end" })
  if (busIndex >= 0 && at(here) - at(busIndex) >= LABEL_GAP) {
    labels.push({ left: at(busIndex), text: stops[busIndex].name, tone: "muted", align: "start" })
  }

  let progress = ""
  if (withBus && buses === null) progress = "車輛位置暫時查不到"
  else if (busIndex >= 0) {
    const away = here - busIndex
    progress = away === 0 ? "進站中" : `前 ${away} 站 · ${stops[busIndex].name}`
  }

  return {
    dots,
    labels,
    bus: busIndex >= 0 ? Math.min(at(busIndex + (arriving ? 0 : 0.5)), at(here)) : null,
    progress,
    span: dest >= 0 ? `本站 → ${stops[dest].name} · ${dest - here} 站` : `往 ${stops[stops.length - 1].name}`,
  }
}
