import { onThemeChange } from "../shared/theme";
import { rendererColors } from "./colors";
import type { MapOverlay, Point } from "./contracts";
import {
  bend,
  bridge,
  ease,
  FADE_MS,
  type Flight,
  type Leg,
  type Places,
  RING_MS,
  RingLimit,
  STILL_MS,
  samePlace,
  schedule,
  type TimedLeg,
  type Timeline,
} from "./flight";
import { lineOwner, OWNER_COLORS } from "./line-look";
import {
  LINK_CASING_WIDTH,
  lineStrength,
  RADIO_LINE_WIDTHS,
  routeWidthDelta,
} from "./link-signal";
import { routeWidth } from "./route-width";
import {
  isLinkTypeVisible,
  normalizeTrafficVisibility,
  type TrafficVisibility,
} from "./traffic-visibility";

/** How many packets move at once, and how many more wait for their turn. */
export const MOVING = 3;
export const WAITING = 5;
/** Packets that arrive together start one after another, so each note can be read. */
const GAP_MS = 1_000;
/** BunnyUI waits this long for an answer. */
const ASK_MS = 60_000;
/** A waiting request fades out and in again. This is slow enough to be calm. */
const BREATH_MS = 2_800;
const BREATH_DEPTH = 0.6;
/** A slow fade looks smooth with fewer frames than movement needs. */
const BREATH_FRAME_MS = 50;
/** How long a line takes to show how its request ended. */
const CHANGE_MS = RING_MS;
const TAIL_PX = 90;
const SAMPLES = 32;
/** What the middle of a line says: the way is not known, or no answer came. */
type Mark = "?" | "×";
/** A font draws a cross small and high, so it needs its own size and place. */
const MARKS = {
  "?": { size: 13, down: 1 },
  "×": { size: 20, down: 3 },
} as const satisfies Record<Mark, { size: number; down: number }>;
const SOLID: number[] = [];
const spacedDashes = (mark: number, width: number): number[] => [
  mark,
  Math.max(8, width + 4),
];

/** A route that a person asked for. It stays on the map until they leave. */
export interface TracedRoute {
  from: string | null;
  to: string;
  /** Unset while nobody knows the way. */
  legs: Leg[] | null;
  /** How the request ended. Unset while an answer can still come. */
  end?: "answered" | "lost";
  /** The line fades out and in, to say that BunnyUI still waits. */
  breathing?: boolean;
  /** The request was just sent, so rings start at the sender. */
  sending: boolean;
  /** Plays the way once. Otherwise all of it appears at the same time. */
  moving: boolean;
}

interface Active {
  flight: Flight;
  start: number;
  timeline: Timeline | null;
  still: boolean;
}

export interface PacketPlayer {
  /** Shows a packet, or lets it wait. False says that too many already wait. */
  play(flight: Flight): boolean;
  trace(route: TracedRoute | null): void;
  /** Chooses which ordinary hop types are drawn without replaying paths. */
  setVisibility(next: TrafficVisibility): void;
  /** Drops everything that moves or waits. A traced route stays. */
  stop(): void;
  dispose(): void;
}

/**
 * Draws packets on their own layer, so the map is not drawn again for a step.
 * Frames run only while something moves.
 */
export function createPacketPlayer(
  overlay: MapOverlay,
  /** Whether a radio is the person's own. */
  isOwn: (id: string) => boolean,
  onstart: (id: string) => void,
  onvisible?: (flight: Flight | null) => void,
  nameOf: (id: string) => string = (id) => id,
): PacketPlayer {
  const canvas = document.createElement("canvas");
  canvas.className = "packet-canvas";
  canvas.setAttribute("aria-hidden", "true");
  overlay.mount(canvas);
  const context = canvas.getContext("2d");
  const lessMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const limit = new RingLimit();
  const waiting: Flight[] = [];
  let active: Active[] = [];
  /** Questions without an answer yet, by the flight that asked. */
  const asked = new Map<
    string,
    { flight: Flight; from: string; to: string; until: number }
  >();
  let traced: {
    route: TracedRoute;
    /** The hops that the map can draw. */
    legs: Leg[];
    start: number;
    timeline: Timeline;
    /** The line of this request still moved, so it fades to how it ended. */
    changes: boolean;
  } | null = null;
  let breathStart = 0;
  let places: Places = new Map();
  let colors = rendererColors();
  let fontFamily = "";
  let frame = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let turn: ReturnType<typeof setTimeout> | undefined;
  let lastStart = Number.NEGATIVE_INFINITY;
  let lookups = 0;
  let disposed = false;
  let visible: Flight | null = null;
  let visibility = normalizeTrafficVisibility();

  const bothVisible = (): boolean => visibility.radio && visibility.mqtt;
  const legVisible = (leg: Leg): boolean =>
    leg.transportUnknown
      ? bothVisible()
      : isLinkTypeVisible(Boolean(leg.mqtt), visibility);
  const legsOf = (flight: Flight): Leg[] => flight.steps.flat();

  function wanted(): Set<string> {
    const ids = new Set<string>();
    for (const { flight } of active) {
      if (flight.origin) ids.add(flight.origin);
      for (const leg of legsOf(flight)) ids.add(leg.from).add(leg.to);
    }
    for (const { from, to } of asked.values()) ids.add(from).add(to);
    if (traced) {
      if (traced.route.from) ids.add(traced.route.from);
      ids.add(traced.route.to);
      for (const leg of traced.route.legs ?? []) ids.add(leg.from).add(leg.to);
    }
    return ids;
  }

  /** Groups change with the picture, so the places are asked again when it rests. */
  async function locate(): Promise<void> {
    const lookup = ++lookups;
    const found = await overlay.places(wanted());
    if (disposed || lookup !== lookups) return;
    places = found;
    if (traced) traced.legs = bridge(traced.route.legs ?? [], places);
    const now = performance.now();
    for (const item of active) {
      if (item.timeline) continue;
      item.start = now;
      item.timeline = begin(item.flight, now);
    }
    if (traced && traced.start < 0) {
      traced.start = now;
      traced.timeline = beginRoute(traced.route, now);
      if (traced.changes)
        traced.timeline.end = Math.max(traced.timeline.end, CHANGE_MS);
    }
    describe();
    request();
  }

  const begin = (flight: Flight, now: number): Timeline =>
    limited(schedule(flight, places), now);

  function limited(timeline: Timeline, now: number): Timeline {
    timeline.rings = timeline.rings.filter((ring) => {
      const place = places.get(ring.at);
      return place && limit.allow(place, now + ring.start);
    });
    return timeline;
  }

  function beginRoute(route: TracedRoute, now: number): Timeline {
    if (route.legs)
      return route.moving
        ? begin(
            {
              id: "",
              origin: route.from,
              steps: route.legs.map((leg) => [leg]),
              traced: true,
            },
            now,
          )
        : { legs: [], rings: [], end: 0 };
    const origin = route.from;
    return route.sending && origin
      ? limited(
          {
            legs: [],
            rings: [0, 1, 2].map((turn) => ({
              at: origin,
              start: turn * RING_MS,
              size: 1.5,
            })),
            end: 3 * RING_MS,
          },
          now,
        )
      : { legs: [], rings: [], end: 0 };
  }

  /** The records of what is drawn, for tests and for support. */
  function describe(): void {
    const drawn = [
      ...active.flatMap(({ flight, timeline }) =>
        (timeline?.legs ?? []).filter(
          (leg) => flight.traced || legVisible(leg),
        ),
      ),
      ...(traced?.legs ?? []),
    ];
    canvas.dataset.moving = String(active.length);
    canvas.dataset.asked = [...asked.values()]
      .filter(
        ({ flight, from, to }) =>
          (flight.traced || bothVisible()) &&
          places.has(from) &&
          places.has(to),
      )
      .map(({ from, to }) => `${from} to ${to}`)
      .join(", ");
    canvas.dataset.paths = drawn
      .map((leg) => {
        const way = leg.via
          ? `over ${leg.via.length} to`
          : leg.mqtt
            ? "mqtt"
            : leg.known
              ? "to"
              : "unknown";
        return `${leg.from} ${way} ${leg.to}`;
      })
      .join(", ");
    canvas.dataset.trace = !traced
      ? ""
      : traced.route.legs
        ? "answered"
        : (traced.route.end ?? "asked");
  }

  /** Starts the next packet if one waits, a place is free, and its turn came. */
  function next(): void {
    clearTimeout(turn);
    if (disposed || !waiting.length || active.length >= MOVING) return;
    const now = performance.now();
    if (now < lastStart + GAP_MS) {
      turn = setTimeout(next, lastStart + GAP_MS - now + 1);
      return;
    }
    const flight = waiting.shift();
    if (!flight) return;
    lastStart = now;
    active.push({
      flight,
      start: now,
      timeline: null,
      still: lessMotion.matches,
    });
    if (flight.answers) asked.delete(flight.answers);
    if (flight.origin && flight.asks)
      asked.set(flight.id, {
        flight,
        from: flight.origin,
        to: flight.asks,
        until: now + ASK_MS,
      });
    onstart(flight.id);
    void locate();
    next();
  }

  const endOf = (item: Active): number =>
    item.timeline
      ? item.start + (item.still ? STILL_MS : item.timeline.end)
      : Number.POSITIVE_INFINITY;

  /** Draws now, and once more only if a later moment looks different. */
  function draw(now: number): void {
    frame = 0;
    if (disposed) return;
    const count = active.length;
    active = active.filter((item) => endOf(item) > now);
    const questions = asked.size;
    for (const [id, { until }] of asked) if (until <= now) asked.delete(id);
    if (active.length !== count || asked.size !== questions) describe();
    next();
    paint(now);
    clearTimeout(timer);
    const moves =
      active.some((item) => item.timeline && !item.still) || tracing(now);
    if (moves) request();
    else {
      const until = Math.min(
        ...active.map(endOf),
        ...[...asked.values()].map((question) => question.until),
        breathes() ? now + BREATH_FRAME_MS : Number.POSITIVE_INFINITY,
      );
      if (Number.isFinite(until))
        timer = setTimeout(request, Math.max(0, until - now) + 1);
    }
  }

  const tracing = (now: number): boolean =>
    traced !== null &&
    traced.start >= 0 &&
    !lessMotion.matches &&
    now < traced.start + traced.timeline.end;

  const breathes = (): boolean =>
    Boolean(traced?.route.breathing) &&
    !lessMotion.matches &&
    places.has(traced?.route.from ?? "") &&
    places.has(traced?.route.to ?? "");

  /** How much of a waiting line shows now. */
  const breath = (now: number): number =>
    1 -
    (BREATH_DEPTH *
      (1 - Math.cos((2 * Math.PI * (now - breathStart)) / BREATH_MS))) /
      2;

  function request(): void {
    if (!frame && !disposed) frame = requestAnimationFrame(draw);
  }

  function paint(now: number): void {
    if (!context) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const ratio = Math.min(2, devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * ratio))
      canvas.width = Math.round(width * ratio);
    if (canvas.height !== Math.round(height * ratio))
      canvas.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    context.lineCap = context.lineJoin = "round";
    const weight = routeWidth(overlay.zoomLevel());
    let drawn: Flight | null = null;
    for (const { flight, from, to } of asked.values()) {
      const start = pointOf(from);
      const end = pointOf(to);
      if (!start || !end) continue;
      if (flight.traced || bothVisible())
        paintQuestion(
          start,
          end,
          weight,
          flight.traced ? colors.lineTrace : colors.line,
          flight.traced ? "?" : "",
        );
      drawn = flight;
    }
    if (traced) paintTrace(now, weight);
    for (const { flight, timeline, start, still } of active) {
      if (!timeline) continue;
      const hopWidth = flight.traced ? weight : undefined;
      const legs = flight.traced
        ? timeline.legs
        : timeline.legs.filter(legVisible);
      const showRings = flight.traced || bothVisible() || legs.length > 0;
      if (still) {
        paintStill(
          legs,
          showRings ? flight.origin : null,
          ringColor(flight),
          hopWidth,
        );
        if (
          timeline.legs.length ||
          (flight.origin && places.has(flight.origin))
        )
          drawn = flight;
      } else {
        for (const leg of legs) paintLeg(leg, now - start, null, hopWidth);
        if (showRings) paintRings(timeline, now - start, ringColor(flight));
        if (timeline.legs.length || timeline.rings.length) drawn = flight;
      }
    }
    if (drawn !== visible || (!drawn && !active.length && !waiting.length)) {
      visible = drawn;
      onvisible?.(drawn);
    }
  }

  /** Only the person's own radios ask. A traceroute also asks for the way. */
  function paintQuestion(
    from: Point,
    to: Point,
    weight: number,
    color: string,
    mark: Mark | "",
    alpha = 1,
  ): void {
    stroke([from, to], 0.85 * alpha, spacedDashes(2, weight), weight, color);
    if (mark)
      question(
        { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 },
        color,
        mark,
        alpha,
      );
  }

  const ringColor = ({ traced, origin }: Flight): string =>
    traced ? colors.lineTrace : sideColor(origin !== null && isOwn(origin));

  const sideColor = (own: boolean): string =>
    own ? colors.line : colors.lineOther;

  /** A hop of a route that arrived has the color of any other line of its owner. */
  const settledColor = (leg: Pick<Leg, "from" | "to">, opened: string) =>
    colors[OWNER_COLORS[lineOwner([leg.from, leg.to], isOwn, opened)]];

  function paintTrace(now: number, weight: number): void {
    if (!traced) return;
    const { route, start, timeline } = traced;
    const elapsed = now - start;
    const from = pointOf(route.from);
    const to = pointOf(route.to);
    // Until the places are here, the line stays as it was.
    const changed =
      !traced.changes || lessMotion.matches
        ? 1
        : start < 0
          ? 0
          : Math.min(1, Math.max(0, elapsed) / CHANGE_MS);
    if (from && to) {
      if (!route.end && !route.legs)
        paintQuestion(
          from,
          to,
          weight,
          colors.lineTrace,
          "?",
          breathes() ? breath(now) : 1,
        );
      else if (changed < 1)
        paintQuestion(
          from,
          to,
          weight,
          colors.lineTrace,
          "?",
          breath(now) * (1 - changed),
        );
      if (route.end && !route.legs && changed > 0)
        paintQuestion(
          from,
          to,
          weight,
          route.end === "lost"
            ? colors.lineLost
            : settledColor({ from: route.from ?? "", to: route.to }, route.to),
          route.end === "lost" ? "×" : "?",
          changed,
        );
    }
    if (!route.legs) {
      if (lessMotion.matches) {
        if (from && start >= 0 && route.sending)
          circle(from, 30, 1, 3, colors.lineTrace);
      } else if (start >= 0) paintRings(timeline, elapsed, colors.lineTrace);
      return;
    }
    if (tracing(now)) {
      for (const leg of timeline.legs)
        paintLeg(leg, elapsed, settledColor(leg, route.to), weight);
      paintRings(timeline, elapsed, colors.lineTrace);
    } else if (changed === 1) {
      for (const leg of traced.legs)
        paintWhole(leg, weight, settledColor(leg, route.to));
    }
  }

  const pointOf = (id: string | null): Point | null => {
    if (id === null) return null;
    const place = places.get(id);
    return place ? overlay.project(place) : null;
  };

  function curveOf(leg: Leg): ((part: number) => Point) | null {
    const from = places.get(leg.from);
    const to = places.get(leg.to);
    return from && to && !samePlace(from, to)
      ? bend(overlay.project(from), overlay.project(to))
      : null;
  }

  const sample = (
    curve: (part: number) => Point,
    from: number,
    to: number,
  ): Point[] =>
    Array.from({ length: SAMPLES + 1 }, (_, index) =>
      curve(from + ((to - from) * index) / SAMPLES),
    );

  function paintLeg(
    leg: TimedLeg,
    elapsed: number,
    /** The hop stays on the map, and fades to this color when it ends. */
    settled: string | null,
    weight?: number,
  ): void {
    const part = (elapsed - leg.start) / leg.duration;
    if (part < 0) return;
    if (part >= 1) {
      if (settled) {
        const change = (elapsed - leg.start - leg.duration) / CHANGE_MS;
        if (change < 1) paintWhole(leg, weight);
        paintWhole(leg, weight, settled, Math.min(1, change));
        return;
      }
      const fade = 1 - (elapsed - leg.start - leg.duration) / FADE_MS;
      if (fade <= 0) return;
      const curve = curveOf(leg);
      if (curve)
        strokeLeg(
          leg,
          sample(curve, 0, 1),
          fade * (leg.known ? 1 : 0.8),
          weight,
        );
      return;
    }
    const curve = curveOf(leg);
    if (!curve) return;
    const along = ease(part);
    const head = curve(along);
    if (leg.known) {
      const from = settled ? 0 : Math.max(0, along - tailFraction(curve));
      strokeLeg(leg, sample(curve, from, along), 1, weight);
      disc(head, 7, colorOf(leg, weight), colors.backplate, 2);
    } else {
      strokeLeg(leg, sample(curve, 0, 1), 0.8, weight);
      if (leg.via) disc(head, 7, colors.backplate, colorOf(leg, weight), 2.5);
      else question(head, colorOf(leg, weight));
    }
  }

  /** Keep the tail a consistent screen length as the map zooms. */
  function tailFraction(curve: (part: number) => Point): number {
    let length = 0;
    let previous = curve(0);
    for (let index = 1; index <= SAMPLES; index++) {
      const point = curve(index / SAMPLES);
      length += Math.hypot(point.x - previous.x, point.y - previous.y);
      previous = point;
    }
    return Math.min(0.6, TAIL_PX / (length || 1));
  }

  function paintStill(
    legs: readonly Leg[],
    origin: string | null,
    color: string,
    weight?: number,
  ): void {
    for (const leg of legs) paintWhole(leg, weight);
    const point = origin ? pointOf(origin) : null;
    if (point) circle(point, 18, 1, 3, color);
  }

  /** An arrow shows the direction of a traced or unknown hop. */
  function paintWhole(
    leg: Leg,
    weight?: number,
    color = colorOf(leg, weight),
    alpha = 1,
  ): void {
    const curve = curveOf(leg);
    if (!curve || !context) return;
    strokeLeg(leg, sample(curve, 0, 1), alpha, weight, color);
    if (leg.via) passed(leg.via, curve, color, alpha);
    else if (!leg.known) question(curve(0.5), color, "?", alpha);
    if (weight === undefined && leg.known) return;
    const part = leg.known ? 0.5 : leg.via ? 0.85 : 0.7;
    const at = curve(part);
    const ahead = curve(part + 0.02);
    context.save();
    context.translate(at.x, at.y);
    context.rotate(Math.atan2(ahead.y - at.y, ahead.x - at.x));
    stroke(
      [
        { x: -5, y: -6 },
        { x: 4, y: 0 },
        { x: -5, y: 6 },
      ],
      alpha,
      SOLID,
      3,
      color,
    );
    context.restore();
  }

  function paintRings(
    timeline: Timeline,
    elapsed: number,
    color: string,
  ): void {
    for (const { at, start, size } of timeline.rings) {
      const part = (elapsed - start) / RING_MS;
      const point = part >= 0 && part < 1 ? pointOf(at) : null;
      if (point)
        circle(
          point,
          12 + 34 * size * part,
          1 - part * part,
          3.5 - 2.5 * part,
          color,
        );
    }
  }

  /** Only a hop of a traced route has a width of its own. */
  const colorOf = (leg: Leg, traceWidth?: number): string =>
    traceWidth === undefined
      ? sideColor(isOwn(leg.from) || isOwn(leg.to))
      : colors.lineTrace;

  /** Each hop looks like its way: by radio, over MQTT, or not known. */
  function strokeLeg(
    leg: Leg,
    points: readonly Point[],
    alpha: number,
    weight?: number,
    color = colorOf(leg, weight),
  ): void {
    if (leg.mqtt) {
      const width = weight ?? 4;
      stroke(points, alpha, spacedDashes(0, width), width, color, SOLID);
      return;
    }
    const width =
      weight === undefined
        ? 3
        : leg.known
          ? RADIO_LINE_WIDTHS[lineStrength(leg.snr_db)] +
            routeWidthDelta(weight)
          : weight;
    stroke(
      points,
      alpha,
      leg.known ? SOLID : spacedDashes(leg.via ? 12 : 2, width),
      width,
      color,
    );
  }

  function stroke(
    points: readonly Point[],
    alpha: number,
    dashes: number[],
    width: number,
    color: string,
    edgeDashes = dashes,
  ): void {
    if (!context) return;
    context.beginPath();
    for (const { x, y } of points) context.lineTo(x, y);
    context.setLineDash(edgeDashes);
    context.globalAlpha = alpha;
    // The edge keeps a path visible over every map.
    context.strokeStyle = colors.backplate;
    context.lineWidth = width + LINK_CASING_WIDTH;
    context.stroke();
    context.setLineDash(dashes);
    context.strokeStyle = color;
    context.lineWidth = width;
    context.stroke();
    context.setLineDash(SOLID);
    context.globalAlpha = 1;
  }

  function circle(
    { x, y }: Point,
    radius: number,
    alpha: number,
    width: number,
    color: string,
  ): void {
    if (!context) return;
    context.beginPath();
    context.arc(x, y, radius, 0, 2 * Math.PI);
    context.globalAlpha = alpha;
    context.strokeStyle = colors.backplate;
    context.lineWidth = width + LINK_CASING_WIDTH;
    context.stroke();
    context.strokeStyle = color;
    context.lineWidth = width;
    context.stroke();
    context.globalAlpha = 1;
  }

  function disc(
    { x, y }: Point,
    radius: number,
    fill: string,
    edge: string,
    width: number,
  ): void {
    if (!context) return;
    context.beginPath();
    context.arc(x, y, radius, 0, 2 * Math.PI);
    context.fillStyle = fill;
    context.fill();
    context.strokeStyle = edge;
    context.lineWidth = width;
    context.stroke();
  }

  /** Radios between the ends are not known, so the dot is hollow and asks. */
  function question(
    point: Point,
    color: string,
    mark: Mark = "?",
    alpha = 1,
  ): void {
    if (!context) return;
    context.globalAlpha = alpha;
    disc(point, 9, colors.backplate, color, 2.5);
    context.fillStyle = color;
    fontFamily ||= getComputedStyle(canvas).fontFamily;
    const { size, down } = MARKS[mark];
    context.font = `800 ${size}px ${fontFamily}`;
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(mark, point.x, point.y + down);
    context.globalAlpha = 1;
  }

  /** Says which radios a line passes, because the map has no place for them. */
  function passed(
    via: readonly string[],
    curve: (part: number) => Point,
    color: string,
    alpha: number,
  ): void {
    if (!context) return;
    const [first = ""] = via;
    const name = nameOf(first);
    const text =
      via.length > 1
        ? `${via.length} radios`
        : name.length > 16
          ? `${name.slice(0, 15)}…`
          : name;
    fontFamily ||= getComputedStyle(canvas).fontFamily;
    context.font = `700 12px ${fontFamily}`;
    const width = context.measureText(text).width + 14;
    const { x, y } = curve(0.5);
    const start = curve(0);
    const end = curve(1);
    // A short line has no room for words beside its ends.
    if (Math.hypot(end.x - start.x, end.y - start.y) < width + 24) {
      context.globalAlpha = alpha;
      disc({ x, y }, 5, colors.backplate, color, 2.5);
      context.globalAlpha = 1;
      return;
    }
    context.globalAlpha = alpha;
    context.beginPath();
    context.roundRect(x - width / 2, y - 10, width, 20, 10);
    context.fillStyle = colors.backplate;
    context.fill();
    context.strokeStyle = color;
    context.lineWidth = 2;
    context.stroke();
    context.fillStyle = color;
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(text, x, y + 1);
    context.globalAlpha = 1;
  }

  const shows = (): boolean =>
    active.length > 0 || asked.size > 0 || traced !== null;
  const unfollow = overlay.follow((resting) => {
    if (!shows()) return;
    if (resting) void locate();
    request();
  });
  const recolor = (): void => {
    colors = rendererColors();
    fontFamily = "";
    if (shows()) request();
  };
  const stopTheme = onThemeChange(recolor);
  const forced = matchMedia("(forced-colors: active)");
  forced.addEventListener("change", recolor);
  const motionChanged = (): void => {
    for (const item of active) item.still = lessMotion.matches;
    if (shows()) request();
  };
  lessMotion.addEventListener("change", motionChanged);
  const resize = new ResizeObserver(() => {
    if (shows()) request();
  });
  resize.observe(canvas);
  describe();

  return {
    play(flight) {
      if (disposed) return false;
      if (active.length + waiting.length >= MOVING + WAITING) return false;
      waiting.push(flight);
      next();
      return true;
    },
    trace(route) {
      const before = traced?.route;
      const waited =
        Boolean(before?.breathing) &&
        before?.from === route?.from &&
        before?.to === route?.to;
      if (route?.breathing && !before?.breathing)
        breathStart = performance.now();
      traced = route
        ? {
            route,
            legs: [],
            start: -1,
            timeline: { legs: [], rings: [], end: 0 },
            // A route that does not play is there at once.
            changes: waited && (route.legs ? route.moving : Boolean(route.end)),
          }
        : null;
      if (route) {
        overlay.reveal(wanted());
        void locate();
      } else {
        describe();
        request();
      }
    },
    setVisibility(next) {
      const normalized = normalizeTrafficVisibility(next);
      if (
        normalized.radio === visibility.radio &&
        normalized.mqtt === visibility.mqtt
      )
        return;
      visibility = normalized;
      describe();
      if (shows()) request();
    },
    stop() {
      waiting.length = 0;
      active = [];
      asked.clear();
      clearTimeout(turn);
      lastStart = Number.NEGATIVE_INFINITY;
      limit.clear();
      if (traced) {
        traced.start = performance.now();
        traced.timeline = { legs: [], rings: [], end: 0 };
        traced.changes = false;
        traced.route = { ...traced.route, moving: false, sending: false };
      }
      describe();
      request();
    },
    dispose() {
      disposed = true;
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      clearTimeout(turn);
      unfollow();
      stopTheme();
      forced.removeEventListener("change", recolor);
      lessMotion.removeEventListener("change", motionChanged);
      resize.disconnect();
      canvas.remove();
    },
  };
}
