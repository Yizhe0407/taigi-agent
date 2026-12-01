export type DepartureSection =
  | "available"
  | "not_departed"
  | "last_departed"
  | "unknown"

export type DepartureDecision =
  | "arriving_soon"
  | "can_wait"
  | "long_wait"
  | "not_departed"
  | "last_departed"
  | "unknown"

export type DepartureSummary = {
  availableCount: number
  notDepartedCount: number
  lastDepartedCount: number
  unknownCount: number
}

export type DepartureRouteStatus = {
  id: string
  route: string
  routeId: string
  direction: string
  goBack: number
  section: DepartureSection
  decision: DepartureDecision
  statusText: string
  decisionText: string
  minutes: number | null
  scheduledTime: string | null
  carId: string | null
}

export type StopDepartureSnapshot = {
  stopName: string
  directionFilter: number | null
  updatedAt: string
  summary: DepartureSummary
  routes: DepartureRouteStatus[]
}

export type RouteStopDetail = {
  seq: number
  name: string
  isCurrentStop: boolean
  statusText: string
  minutes: number | null
  scheduledTime: string | null
  /** Plate of the bus this stop's estimate is for; matches `RouteBus.vehicleId`. */
  carId: string | null
}

export type RouteBus = {
  seq: number
  /** Pulling in to (or standing at) `seq`; false once it has left for the next stop. */
  arriving: boolean
  vehicleId: string
}

export type RouteDirectionDetail = {
  goBack: number
  label: string
  stops: RouteStopDetail[]
  /** null: positions unavailable right now; []: no bus running. */
  buses: RouteBus[] | null
}

export type DepartureRouteDetail = {
  route: string
  routeId: string
  stopName: string
  directionFilter: number | null
  directions: RouteDirectionDetail[]
}
