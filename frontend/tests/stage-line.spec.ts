import { describe, expect, it } from "vitest"

import type { RouteStopDetail } from "@/features/departures/types"
import { stageLine, type StageRow } from "@/features/departures/utils/stage-line"

const names = ["起站", "斗六國小", "中站", "斗六火車站", "大學路", "後站", "雲科大", "終點"]
const stops: RouteStopDetail[] = names.map((name, i) => ({
  seq: i + 1,
  name,
  isCurrentStop: name === "斗六火車站",
  statusText: "",
  minutes: i * 3,
  scheduledTime: null,
  carId: i >= 2 ? "OURS" : null,
}))

function bus(seq: number, arriving: boolean, vehicleId = "OURS") {
  return { seq, arriving, vehicleId }
}

function text(rows: StageRow[]): string[] {
  return rows.map((row) => (row.kind === "gap" ? `⋮${row.count}` : row.tone === "stop" ? row.name : `${row.name}:${row.tone}`))
}

describe("stageLine", () => {
  it("names every stop from the approaching bus through this stop to the destination", () => {
    const line = stageLine(stops, [bus(2, false)], "雲科大", true, 10)!
    expect(text(line.rows)).toEqual(["斗六國小", "中站", "斗六火車站:here", "大學路", "後站", "雲科大:dest"])
    expect(line.bus).toBe(0.5)
    expect(line.hereRow).toBe(2)
    expect(line.vehicle).toBe("OURS")
    expect(line.progress).toBe("車子剛開過 斗六國小，再 2 站到這裡")
    expect(line.onward).toBe("繼續開往 終點")
    expect(line.ride).toEqual({ name: "雲科大", stops: 3, minutes: 18 })
  })

  it("folds the stops farthest from this stop when the column is short", () => {
    const line = stageLine(stops, [bus(1, true)], "終點", true, 7)!
    expect(text(line.rows)).toEqual(["起站", "斗六國小", "中站", "斗六火車站:here", "大學路", "⋮2", "終點:dest"])
    const short = stageLine(stops, [bus(1, true)], "終點", true, 5)!
    expect(text(short.rows)).toEqual(["起站", "⋮2", "斗六火車站:here", "⋮3", "終點:dest"])
    expect(line.bus).toBe(0)
    expect(line.onward).toBeNull()
  })

  it("keeps the stops nearest this stop, the road ahead first", () => {
    const line = stageLine(stops, [bus(1, true)], null, true, 5)!
    expect(text(line.rows)).toEqual(["起站", "⋮2", "斗六火車站:here", "大學路", "⋮2"])
  })

  it("picks the nearest bus that has not passed this stop", () => {
    const line = stageLine(stops, [bus(1, true), bus(3, true), bus(5, false)], "雲科大", true, 10)!
    expect(line.progress).toBe("車子在 中站，下一站就到")
    expect(text(line.rows)[0]).toBe("中站")
  })

  it("says the bus is pulling in when it is at this stop", () => {
    const line = stageLine(stops, [bus(4, true)], "雲科大", true, 10)!
    expect(line.progress).toBe("車子正在進站")
    expect(line.bus).toBe(0)
    expect(text(line.rows)[0]).toBe("斗六火車站:here")
  })

  it("separates unknown positions from no bus on the road", () => {
    expect(stageLine(stops, null, "雲科大", true, 10)!.progress).toBe("車輛位置暫時查不到")
    const none = stageLine(stops, [], "雲科大", true, 10)!
    expect(none.progress).toBe("")
    expect(none.bus).toBeNull()
    expect(text(none.rows)[0]).toBe("斗六火車站:here")
  })

  it("draws only the road ahead for a route question", () => {
    const line = stageLine(stops, [bus(2, false)], "雲科大", false, 10)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲科大:dest"])
    expect(line.bus).toBeNull()
  })

  it("gives the arrival time only when the destination's estimate names this bus", () => {
    const other = stops.map((stop) => (stop.name === "雲科大" ? { ...stop, carId: "OTHER" } : stop))
    expect(stageLine(other, [bus(2, false)], "雲科大", true, 10)!.ride).toEqual({ name: "雲科大", stops: 3, minutes: null })
    expect(stageLine(stops, null, "雲科大", true, 10)!.ride!.minutes).toBeNull()
    expect(stageLine(stops, [], null, true, 10)!.ride).toBeNull()
  })

  it("has nowhere onward when this stop is the terminal", () => {
    const ending = stops.slice(0, 4)
    expect(stageLine(ending, [], null, true, 10)!.onward).toBeNull()
  })

  it("never draws the terminal as a stop when no destination was asked", () => {
    const line = stageLine(stops, [], null, true, 10)!
    expect(text(line.rows)).toEqual(["斗六火車站:here", "大學路", "後站", "雲科大"])
    expect(line.onward).toBe("開往 終點")
    expect(line.ride).toBeNull()
    expect(line.vehicle).toBeNull()
  })
})
