import { describe, expect, it, vi } from "vitest";
import { IMPERIAL, METRIC, type Units } from "../../shared/units";
import { buildSummaryQuery } from "./api";
import type { StorageStatus, SummaryItem, SummaryMeasure } from "./contracts";
import {
  buildExportPath,
  clampExportLimit,
  downloadExportPage,
  fixedExportFilename,
} from "./export";
import {
  storageCatalogFixtures,
  storageStatusNormal,
  storageStatusRestricted,
  storageStatusUnknown,
  summaryPageFixture,
} from "./fixtures";
import {
  bucketStateLabel,
  defaultRange,
  formatBytes,
  formatGrowthPerDay,
  formatMeasureValue,
  formatProjectedDays,
  GIGABYTE,
  isBucketUncertainOrIncomplete,
  limitEffect,
  measureNote,
  mergeSummaryBuckets,
  parseGigabytes,
  pressureNotice,
  rangeFields,
  readRange,
  toGigabytes,
  usageSentence,
  usedBytes,
} from "./format";

describe("sizes", () => {
  it("keeps what is not known apart from zero", () => {
    for (const unknown of [null, undefined, Number.NaN, -1])
      expect(formatBytes(unknown)).toBe("Unknown");
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(GIGABYTE)).toBe("1 GB");
    expect(formatGrowthPerDay(null)).toBe("Too early to tell");
    expect(formatProjectedDays(null)).toBe("Too early to tell");
    expect(formatProjectedDays(0)).toBe("0 days");
    expect(formatProjectedDays(0.4)).toBe("Less than 1 day");
    expect(formatProjectedDays(1)).toBe("1 day");
  });

  it("reads gigabytes, and refuses what is not a usable size", () => {
    expect(parseGigabytes("20", 1)).toBe(20 * GIGABYTE);
    expect(parseGigabytes(" 0.5 ", 0)).toBe(GIGABYTE / 2);
    expect(parseGigabytes("0", 0)).toBe(0);
    for (const wrong of ["", "0", "-5", "1e5", "abc", "9007199254740992"])
      expect(parseGigabytes(wrong, 1), wrong).toBeNull();
  });

  it("shows a saved size so that saving it again changes nothing", () => {
    expect(toGigabytes(-1)).toBe("");
    expect(toGigabytes(20 * GIGABYTE)).toBe("20");
    for (const bytes of [0, 1, GIGABYTE - 1, 4_509_715_660, 20 * GIGABYTE])
      expect(parseGigabytes(toGigabytes(bytes), 0)).toBe(bytes);
  });

  it("says how much is used only when somebody measured it", () => {
    const limit = 20 * GIGABYTE;
    expect(usageSentence(4 * GIGABYTE, limit, true)).toBe(
      "4 GB used. BunnyUI stops growing at 20 GB.",
    );
    expect(usageSentence(null, limit, true)).toBe(
      "BunnyUI could not measure how much it uses. BunnyUI stops growing at 20 GB.",
    );
    expect(usageSentence(null, limit, false)).toBe(
      "BunnyUI stops growing at 20 GB.",
    );
    expect(usedBytes(storageStatusUnknown())).toBeNull();
  });

  it("gives a notice only when something is wrong", () => {
    expect(pressureNotice("normal")).toBeNull();
    expect(pressureNotice("a_future_stage")).toBeNull();
    expect(pressureNotice("raw_limited")?.text).toContain("raw packets");
    expect(pressureNotice("stopped")?.title).toBe("BunnyUI stopped recording");
  });
});

describe("what new limits change", () => {
  const proposed = { limit_bytes: 1000, minimum_free_bytes: 100 };
  const measured = (
    database_bytes: number,
    free_bytes: number | null = 100,
    wal_bytes = 0,
  ): StorageStatus => ({
    ...storageStatusNormal(),
    usage: {
      measured_at: "2026-12-24T00:00:00Z",
      database_bytes,
      wal_bytes,
      free_bytes,
    },
  });

  it("matches the exact 85, 92, and 97 percent thresholds of the service", () => {
    const stages: Array<[number, string | null]> = [
      [849, null],
      [850, "raw_limited"],
      [919, "raw_limited"],
      [920, "detail_limited"],
      [969, "detail_limited"],
      [970, "stopped"],
    ];
    for (const [used, stage] of stages)
      expect(
        limitEffect(measured(used), proposed)?.stage ?? null,
        String(used),
      ).toBe(stage);
    // Both parts of the database count.
    expect(limitEffect(measured(500, 100, 470), proposed)?.stage).toBe(
      "stopped",
    );
  });

  it("compares sizes beyond floating-point precision exactly", () => {
    const limit_bytes = 9_007_199_254_740_900;
    const threshold = (limit_bytes / 100) * 85;
    const large = { limit_bytes, minimum_free_bytes: 0 };
    expect(limitEffect(measured(threshold - 1), large)).toBeNull();
    expect(limitEffect(measured(threshold), large)?.stage).toBe("raw_limited");
  });

  it("names the measurement and the consequence", () => {
    expect(limitEffect(measured(850), proposed)?.text).toBe(
      "BunnyUI uses 850 B. With these limits, it no longer keeps raw packets, so a key that you add later cannot read them.",
    );
    expect(limitEffect(measured(10, 99), proposed)?.text).toBe(
      "The disk has 99 B free. With these limits, it stops recording new reports.",
    );
  });

  it("stops for too little free space, and never guesses from unknown values", () => {
    expect(limitEffect(measured(10, 100), proposed)).toBeNull();
    expect(limitEffect(measured(10, null), proposed)).toBeNull();
    expect(limitEffect(measured(920, null), proposed)?.stage).toBe(
      "detail_limited",
    );
    expect(limitEffect(null, proposed)).toBeNull();
    expect(limitEffect(storageStatusUnknown(), proposed)).toBeNull();
    expect(limitEffect(measured(Number.NaN), proposed)).toBeNull();
  });
});

describe("UTC bucket alignment and statistics formatting", () => {
  it("starts with the last seven full days", () => {
    const range = defaultRange(Date.parse("2026-12-24T15:32:10Z"));
    expect(range).toEqual({
      since: "2026-12-17T00:00:00Z",
      until: "2026-12-24T00:00:00Z",
    });
    // The last day in the field counts too.
    expect(rangeFields(range, "daily")).toEqual({
      from: "2026-12-17",
      to: "2026-12-23",
    });
    expect(rangeFields(range, "hourly")).toEqual({
      from: "2026-12-16T19:00",
      to: "2026-12-23T19:00",
    });
  });

  it("reads days as UTC, and full hours in the zone of the person", () => {
    expect(readRange("2026-12-23", "2026-12-23", "daily").range).toEqual({
      since: "2026-12-23T00:00:00Z",
      until: "2026-12-24T00:00:00Z",
    });
    expect(
      readRange("2026-12-23T04:00", "2026-12-23T06:00", "hourly").range,
    ).toEqual({ since: "2026-12-23T09:00:00Z", until: "2026-12-23T11:00:00Z" });
    expect(readRange("", "2026-12-23", "daily")).toEqual({
      range: null,
      fromError: "Choose a day.",
      toError: "",
    });
    expect(
      readRange("2026-12-23T04:30", "2026-12-23T06:00", "hourly").fromError,
    ).toBe("Choose a full hour.");
    expect(readRange("2026-12-23", "2026-12-22", "daily").toError).toBe(
      "Choose the first day or a later one.",
    );
    expect(
      readRange("2026-12-23T04:00", "2026-12-23T04:00", "hourly").toError,
    ).toBe("Choose a later hour.");
  });

  it("attaches scope=all only to packets and active_nodes summary queries", () => {
    const packets = buildSummaryQuery({
      family: "packets",
      grain: "daily",
      since: "2026-12-17T00:00:00Z",
      until: "2026-12-24T00:00:00Z",
      limit: 100,
    });
    expect(packets.get("scope")).toBe("all");

    const activeNodes = buildSummaryQuery({
      family: "active_nodes",
      grain: "daily",
      since: "2026-12-17T00:00:00Z",
      until: "2026-12-24T00:00:00Z",
    });
    expect(activeNodes.get("scope")).toBe("all");

    for (const family of [
      "receptions",
      "signal",
      "telemetry",
      "coverage",
    ] as const) {
      const params = buildSummaryQuery({
        family,
        grain: "daily",
        since: "2026-12-17T00:00:00Z",
        until: "2026-12-24T00:00:00Z",
      });
      expect(params.has("scope"), family).toBe(false);
    }
  });

  it("formats non-additive distinct counts, unknown values, bins denominators, and bucket states", () => {
    const distinctMeasure: SummaryMeasure = {
      name: "nodes",
      combination: "distinct",
      additive: false,
    };
    expect(measureNote(distinctMeasure)).toBe("Do not add up");

    const binsMeasure: SummaryMeasure = {
      name: "snr_bins",
      combination: "bins",
      additive: true,
    };
    const row: SummaryItem = {
      bucket_start: "2026-12-22T00:00:00Z",
      dimensions: { source_id: "fixture-source" },
      measures: {
        samples: 13,
        snr_bins: [1, 4, 5],
        snr_min: null,
        snr_max: 0,
      },
    };
    const binsCell = formatMeasureValue(binsMeasure, row, METRIC);
    expect(binsCell.primary).toBe("10 binned samples");
    expect(binsCell.detail).toContain("Bins (3): [1, 4, 5]");
    expect(binsCell.detail).toContain("10 binned of 13 samples (3 unknown)");

    expect(
      formatMeasureValue(
        { name: "snr_min", combination: "minimum", additive: false },
        row,
        METRIC,
      ).primary,
    ).toBe("Unknown");
    expect(
      formatMeasureValue(
        { name: "snr_max", combination: "maximum", additive: false },
        row,
        METRIC,
      ).primary,
    ).toBe("+0.0 dB");

    const fixture = summaryPageFixture();
    const fixtureBuckets = fixture.buckets ?? [];
    expect(mergeSummaryBuckets(fixtureBuckets, fixtureBuckets)).toHaveLength(2);
  });
});

describe("bounded export path and download helper", () => {
  it("builds same-origin bounded export paths and fixed filenames", () => {
    expect(fixedExportFilename("nodes", "csv")).toBe("bunny-ui-nodes.csv");
    expect(fixedExportFilename("summary", "ndjson")).toBe(
      "bunny-ui-summary.ndjson",
    );
    expect(clampExportLimit(999)).toBe(500);
    expect(clampExportLimit(0)).toBe(1);

    const path = buildExportPath({
      kind: "summary",
      format: "csv",
      limit: 100,
      since: "2026-12-17T00:00:00Z",
      until: "2026-12-24T00:00:00Z",
      family: "packets",
      grain: "daily",
      page_cursor: "cursor-2",
    });
    const url = new URL(path, "http://127.0.0.1");
    expect(url.pathname).toBe("/api/v1/exports/summary");
    expect(url.searchParams.get("format")).toBe("csv");
    expect(url.searchParams.get("limit")).toBe("100");
    expect(url.searchParams.get("family")).toBe("packets");
    expect(url.searchParams.get("grain")).toBe("daily");
    expect(url.searchParams.get("scope")).toBe("all");
    expect(url.searchParams.get("page_cursor")).toBe("cursor-2");
  });

  it("parses continuation headers and triggers bounded blob download", async () => {
    const downloads: Array<{ filename: string; size: number }> = [];
    const fetchMock = vi.fn<typeof fetch>(async () => {
      return new Response("node_id,name\nfixture-a,Alpha\n", {
        status: 200,
        headers: {
          "Content-Type": "text/csv",
          "X-Next-Cursor": "exp-next-1",
          "X-Data-Cursor": "data-cur-5",
          "X-Changed-Since-Start": "true",
        },
      });
    });

    const result = await downloadExportPage(
      {
        kind: "nodes",
        format: "csv",
        limit: 100,
        since: "2026-12-17T00:00:00Z",
        until: "2026-12-24T00:00:00Z",
      },
      undefined,
      {
        fetchImpl: fetchMock,
        triggerDownload: (blob, filename) => {
          downloads.push({ filename, size: blob.size });
        },
      },
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "GET",
      credentials: "include",
    });
    expect(downloads).toEqual([{ filename: "bunny-ui-nodes.csv", size: 29 }]);
    expect(result).toMatchObject({
      filename: "bunny-ui-nodes.csv",
      nextCursor: "exp-next-1",
      dataCursor: "data-cur-5",
      changedSinceStart: true,
    });
  });

  it("saves no file when the request is superseded while its body arrives", async () => {
    const controller = new AbortController();
    const triggerDownload = vi.fn();
    const response = new Response("node_id\nfixture-a\n", { status: 200 });
    vi.spyOn(response, "blob").mockImplementation(async () => {
      controller.abort();
      return new Blob(["node_id\nfixture-a\n"]);
    });

    await expect(
      downloadExportPage(
        { kind: "nodes", format: "csv", limit: 100 },
        controller.signal,
        { fetchImpl: async () => response, triggerDownload },
      ),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(triggerDownload).not.toHaveBeenCalled();
  });

  it("provides deterministic fictional catalog stories covering required retention states", () => {
    const stories = storageCatalogFixtures();
    expect(stories.map((story) => story.id)).toEqual([
      "normal",
      "restricted",
      "stopped",
      "unavailable",
      "summary-only",
    ]);
    expect(storageStatusRestricted().pressure.stage).toBe("detail_limited");
    expect(storageStatusUnknown().usage).toBeNull();
  });
});

describe("summary computation status", () => {
  it("treats a final up-to-date bucket as complete and flags late changes", () => {
    const bucket = {
      since: "2026-12-22T00:00:00Z",
      until: "2026-12-23T00:00:00Z",
      state: "final",
      completeness: "complete",
      current: true,
      computed_at: null,
      finalized_at: null,
      late_changes: 0,
    };
    expect(bucketStateLabel(bucket)).toBe("Final");
    expect(isBucketUncertainOrIncomplete(bucket)).toBe(false);
    const late = { ...bucket, late_changes: 1 };
    expect(bucketStateLabel(late)).toBe("Final, with late changes");
    expect(bucketStateLabel({ ...late, current: false })).toBe(
      "Final, with late changes",
    );
    // A provisional bucket is recomputed, so its current flag still applies.
    expect(bucketStateLabel({ ...late, state: "provisional" })).toBe(
      "Not final yet",
    );
    expect(isBucketUncertainOrIncomplete(late)).toBe(true);
    expect(isBucketUncertainOrIncomplete({ ...bucket, current: false })).toBe(
      true,
    );
  });
  it("renders coverage microseconds as seconds at the display boundary", () => {
    expect(
      formatMeasureValue(
        { name: "gap_us", combination: "sum", additive: true },
        {
          bucket_start: "2026-12-22T00:00:00Z",
          dimensions: {},
          measures: { gap_us: 1_500_001 },
        },
        METRIC,
      ).primary,
    ).toBe("1.500001 s");
  });
});

describe("readings in the statistics", () => {
  const cell = (
    name: string,
    measures: Record<string, number | string>,
    units = METRIC,
  ) =>
    formatMeasureValue(
      { name, combination: "maximum", additive: false },
      { bucket_start: "2026-12-22T00:00:00Z", dimensions: {}, measures },
      units,
    ).primary;

  it("shows the values and their unit in one system", () => {
    const measures = {
      samples: 2,
      value_sum: 273.15 + 283.15,
      value_min: 273.15,
      value_max: 283.15,
      unit: "K",
    };
    const all = (units: Units) =>
      Object.keys(measures).map((name) => cell(name, measures, units));
    expect(all(METRIC)).toEqual(["2", "10", "0", "10", "°C"]);
    expect(all(IMPERIAL)).toEqual(["2", "82", "32", "50", "°F"]);
  });

  it("leaves values with one system alone", () => {
    const measures = { value_min: 3.7, unit: "V" };
    expect(cell("value_min", measures, IMPERIAL)).toBe("3.7");
    expect(cell("unit", measures, IMPERIAL)).toBe("V");
  });
});

describe("the longest range", () => {
  it("is checked before a request, and is shorter for single reports", () => {
    const start = "2020-01-01";
    const last = (days: number) =>
      new Date(Date.parse(`${start}T00:00:00Z`) + (days - 1) * 86_400_000)
        .toISOString()
        .slice(0, 10);
    expect(readRange(start, last(2400), "daily").toError).toBe("");
    expect(readRange(start, last(2401), "daily").toError).toBe(
      "Choose at most 2,400 days.",
    );
    expect(readRange(start, last(31), "daily", 31).toError).toBe("");
    expect(readRange(start, last(32), "daily", 31).toError).toBe(
      "Choose at most 31 days.",
    );
  });
});
