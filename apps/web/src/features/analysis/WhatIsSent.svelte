<script lang="ts">
  import { dateTime } from "../../shared/format";
  import type { SiteStatus } from "../../shared/weather-api";
  import FactGrid from "../../ui/FactGrid.svelte";

  let {
    sites,
    keepsData,
  }: {
    sites: readonly SiteStatus[];
    /** The account at OpenRouter does not enforce zero data retention. */
    keepsData: boolean;
  } = $props();
</script>

{#if sites.length}<section
    class="page-column"
    aria-labelledby="stored-weather-heading"
  >
    <h2 id="stored-weather-heading">Stored weather</h2>
    <FactGrid
      facts={sites.map(({ site, reanalysis_since, reanalysis_until }) => [
        site.name,
        reanalysis_since && reanalysis_until
          ? `Weather history between ${dateTime(reanalysis_since)} and ${dateTime(reanalysis_until)}, which can have gaps.`
          : "No weather history yet.",
      ])}
    />
  </section>{/if}
<section class="page-column" aria-labelledby="sent-heading">
  <h2 id="sent-heading">What BunnyUI sends</h2>
  <p>
    To OpenRouter: the question, calculated facts with other names for the
    radios, and up to three earlier questions and answers of the same
    conversation. Each request asks for a service that keeps no data and does
    not train on it. BunnyUI cannot verify what a provider does. OpenRouter
    itself records the time, the model, and the cost. A saved key is never shown
    again.
  </p>
  {#if keepsData}<p>
      Your OpenRouter account does not refuse services that keep data. BunnyUI
      asks for it with each question. You can also turn it on in the privacy
      settings of OpenRouter.
    </p>{/if}
  <p>
    To Open-Meteo: your internet address and the rounded places, several times a
    day while weather is on. A place can be the rounded place of your radio, and
    never its exact position. When you look up a town, Open-Meteo gets the words
    that you typed. Its server logs can keep the requests for up to 90 days. The
    free service is for non-commercial use.
  </p>
  <p>
    Rain or wind at the time of a change does not prove that it was the cause.
    Weather data by <a
      href="https://open-meteo.com/"
      target="_blank"
      rel="noreferrer"
    >
      Open-Meteo.com
    </a>, and towns by
    <a href="https://www.geonames.org/" target="_blank" rel="noreferrer">
      GeoNames
    </a>, both under CC BY 4.0.
  </p>
</section>
