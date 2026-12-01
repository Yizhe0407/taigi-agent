import { describe, expect, it } from "vitest"

import type { RouteStopDetail } from "@/features/departures/types"
import { stageLine, type StageRow } from "@/features/departures/utils/stage-line"

const names = ["起站", "國小", "市場", "醫院", "公所", "中站", "斗六火車站", "大學路", "後站", "雲林溪", "分院", "稅務局", "雲科大", "終點"]
const stops: RouteStopDetail[] = names.map((name, i) => ({
  seq: i + 1,
  name,
  isCurrentStop: name === "斗六火車站",
  statusText: "",
  minutes: i * 3,
  scheduledTime: null,
  carId: i >= 1 ? "OURS" : null,
}))

function bus(seq: number, arriving: boolean, vehicleId = "OURS") {
  return { seq, arriving, vehicleId }
}

function text(rows: StageRow[]): string[] {
  return rows.map((row) => {
    if (row.kind === "gap") return `⋮${row.count}`
    if (row.kind === "upstream") return `↑${row.note}`
    if (row.before !== null) return `${row.name}:${row.before}`
    return row.tone === "stop" ? row.name : `${row.name}:${row.tone}`
  })
}

describe("stageLine for an arrivals question", () => {
  it("keeps the four stops before this one in fixed slots, this stop last", () => {
    const line = stageLine(stops, [bus(4, false)], "稅務局", true)!
    expect(text(line.rows)).toEqual(["↑", "市場:4", "醫院:3", "公所:2", "中站:1", "斗六火車站:here"])
    expect(line.onward).toBeNull()
  })

  it("puts a bus that left a slot between that slot and the next", () => {
    const line = stageLine(stops, [bus(4, false)], "稅務局", true)!
    expect(line.bus).toBe(2.5)
    expect(line.progress).toBe("車子剛開過 醫院，再 3 站到這裡")
    expect(line.vehicle).toBe("OURS")
  })

  it("puts a bus pulling in on its slot", () => {
    expect(stageLine(stops, [bus(6, true)], null, true)!.bus).toBe(4)
  })

  it("tells a bus beyond the slots on the upstream row", () => {
    const line = stageLine(stops, [bus(2, true)], null, true)!
    expect(line.bus).toBe(0)
    expect(text(line.rows)[0]).toBe("↑車子在 國小")
    expect(line.progress).toBe("車子在 國小，再 5 站到這裡")
  })

  it("draws a bus that just left the stop before the first slot already past the upstream row", () => {
    const line = stageLine(stops, [bus(2, false)], null, true)!
    expect(line.bus).toBe(0.5)
    expect(text(line.rows)[0]).toBe("↑剛開過 國小")
  })

  it("draws fewer slots and no upstream row near the start of the route", () => {
    const near = stops.map((s) => ({ ...s, isCurrentStop: s.name === "市場" }))
    const line = stageLine(near, [bus(1, false)], null, true)!
    expect(text(line.rows)).toEqual(["起站:2", "國小:1", "市場:here"])
    expect(line.bus).toBe(0.5)
  })

  it("says the bus is pulling in when it is at this stop", () => {
    const line = stageLine(stops, [bus(7, true)], null, true)!
    expect(line.progress).toBe("車子正在進站")
    expect(line.bus).toBe(5)
  })

  it("draws the bus this stop's estimate names, not the nearest one", () => {
    const line = stageLine(stops, [bus(1, true, "PARKED"), bus(4, false), bus(6, true, "OTHER")], null, true)!
    expect(line.vehicle).toBe("OURS")
    expect(line.bus).toBe(2.5)
  })

  it("draws no bus when this stop's estimate names none or the bus is past", () => {
    const waiting = stops.map((s) => ({ ...s, carId: null }))
    expect(stageLine(waiting, [bus(4, false, "PARKED")], null, true)!.bus).toBeNull()
    const past = stageLine(stops, [bus(8, false)], null, true)!
    expect(past.bus).toBeNull()
    expect(past.progress).toBe("")
    expect(text(past.rows)[0]).toBe("↑")
  })

  it("separates unknown positions from no bus on the road", () => {
    expect(stageLine(stops, null, null, true)!.progress).toBe("車輛位置暫時查不到")
    const none = stageLine(stops, [], null, true)!
    expect(none.progress).toBe("")
    expect(none.bus).toBeNull()
  })

  it("gives the arrival time only when the destination's estimate names this bus", () => {
    expect(stageLine(stops, [bus(4, false)], "稅務局", true)!.ride).toEqual({ name: "稅務局", stops: 5, minutes: 33 })
    const other = stops.map((s) => (s.name === "稅務局" ? { ...s, carId: "OTHER" } : s))
    expect(stageLine(other, [bus(4, false)], "稅務局", true)!.ride!.minutes).toBeNull()
    expect(stageLine(stops, null, "稅務局", true)!.ride!.minutes).toBeNull()
    expect(stageLine(stops, [], null, true)!.ride).toBeNull()
  })
})

describe("stageLine for a route question", () => {
  it("draws this stop to the destination, folding the middle", () => {
    const line = stageLine(stops, [bus(4, false)], "雲科大", false)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲林溪", "⋮2", "雲科大:dest"])
    expect(line.bus).toBeNull()
    expect(line.onward).toBeNull()
  })

  it("names every stop when the ride is short", () => {
    const line = stageLine(stops, [], "雲林溪", false)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲林溪:dest"])
  })

  it("never draws the terminal as a stop when no destination was asked", () => {
    const line = stageLine(stops, [], null, false)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲林溪", "⋮3"])
    expect(line.onward).toBe("開往 終點")
  })

  it("has nowhere onward when this stop is the terminal", () => {
    const ending = stops.slice(0, 7)
    expect(text(stageLine(ending, [], null, false)!.rows)).toEqual(["斗六火車站:here"])
    expect(stageLine(ending, [], null, false)!.onward).toBeNull()
  })
})
