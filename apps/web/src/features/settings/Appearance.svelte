<script lang="ts">
  import { BASEMAP_STYLE, storeBasemap } from "../../shared/basemap";
  import {
    chooseTheme,
    readThemeChoice,
    type ThemeChoice,
  } from "../../shared/theme";
  import { THEMES } from "../../shared/theme-list";
  import { chooseUnits, liveUnitChoice } from "../../shared/unit-choice";
  import type { UnitChoice } from "../../shared/units";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";

  let { basemap = $bindable() }: { basemap: string } = $props();

  const themes: { value: ThemeChoice; label: string }[] = [
    { value: "device", label: "Match this device" },
    ...THEMES.map(({ id, label }) => ({ value: id, label })),
  ];
  const units: { value: UnitChoice; label: string }[] = [
    { value: "device", label: "Match the region of this browser" },
    { value: "imperial", label: "Miles and Fahrenheit" },
    { value: "metric", label: "Kilometers and Celsius" },
  ];
  const maps = [
    { value: BASEMAP_STYLE, label: "Streets and place names" },
    { value: "", label: "No map, only a grid" },
  ];
  let theme = $state(readThemeChoice());
</script>

<svelte:window onstorage={() => (theme = readThemeChoice())} />

<div class="page-column">
  <h1 id="page-heading" tabindex="-1">Appearance</h1>
  <p>These choices apply only to this browser.</p>
  <ChoiceGroup
    legend="Colors"
    options={themes}
    value={theme}
    onchange={(next) => {
      theme = next;
      chooseTheme(next);
    }}
  />
  <ChoiceGroup
    legend="Units"
    options={units}
    value={liveUnitChoice()}
    onchange={chooseUnits}
  />
  <ChoiceGroup
    legend="Map"
    options={maps}
    value={basemap}
    hint="The street map comes from tiles.openfreemap.org, which can see the area you view. The grid asks it for nothing."
    onchange={(next) => {
      basemap = next;
      storeBasemap(next);
    }}
  />
</div>
