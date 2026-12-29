export const PUBLIC_SERVER = "mqtt.meshtastic.org";

/** Every region of the Meshtastic firmware that has a public topic. */
export const REGIONS = [
  ["US", "United States and Canada"],
  ["EU_868", "Europe, 868 MHz"],
  ["EU_433", "Europe, 433 MHz"],
  ["ANZ", "Australia and New Zealand"],
  ["ANZ_433", "Australia and New Zealand, 433 MHz"],
  ["BR_902", "Brazil"],
  ["CN", "China"],
  ["IN", "India"],
  ["JP", "Japan"],
  ["KZ_433", "Kazakhstan, 433 MHz"],
  ["KZ_863", "Kazakhstan, 863 MHz"],
  ["KR", "Korea"],
  ["MY_433", "Malaysia, 433 MHz"],
  ["MY_919", "Malaysia, 919 MHz"],
  ["NP_865", "Nepal"],
  ["NZ_865", "New Zealand, 865 MHz"],
  ["PH_433", "Philippines, 433 MHz"],
  ["PH_868", "Philippines, 868 MHz"],
  ["PH_915", "Philippines, 915 MHz"],
  ["RU", "Russia"],
  ["SG_923", "Singapore"],
  ["TW", "Taiwan"],
  ["TH", "Thailand"],
  ["UA_433", "Ukraine, 433 MHz"],
  ["UA_868", "Ukraine, 868 MHz"],
  ["LORA_24", "Worldwide, 2.4 GHz"],
] as const;

export type Region = (typeof REGIONS)[number][0];

/** Radios of a state publish below its postal code. The whole region is far too much. */
export const STATES = [
  ["AL", "Alabama"],
  ["AK", "Alaska"],
  ["AZ", "Arizona"],
  ["AR", "Arkansas"],
  ["CA", "California"],
  ["CO", "Colorado"],
  ["CT", "Connecticut"],
  ["DE", "Delaware"],
  ["DC", "District of Columbia"],
  ["FL", "Florida"],
  ["GA", "Georgia"],
  ["HI", "Hawaii"],
  ["ID", "Idaho"],
  ["IL", "Illinois"],
  ["IN", "Indiana"],
  ["IA", "Iowa"],
  ["KS", "Kansas"],
  ["KY", "Kentucky"],
  ["LA", "Louisiana"],
  ["ME", "Maine"],
  ["MD", "Maryland"],
  ["MA", "Massachusetts"],
  ["MI", "Michigan"],
  ["MN", "Minnesota"],
  ["MS", "Mississippi"],
  ["MO", "Missouri"],
  ["MT", "Montana"],
  ["NE", "Nebraska"],
  ["NV", "Nevada"],
  ["NH", "New Hampshire"],
  ["NJ", "New Jersey"],
  ["NM", "New Mexico"],
  ["NY", "New York"],
  ["NC", "North Carolina"],
  ["ND", "North Dakota"],
  ["OH", "Ohio"],
  ["OK", "Oklahoma"],
  ["OR", "Oregon"],
  ["PA", "Pennsylvania"],
  ["PR", "Puerto Rico"],
  ["RI", "Rhode Island"],
  ["SC", "South Carolina"],
  ["SD", "South Dakota"],
  ["TN", "Tennessee"],
  ["TX", "Texas"],
  ["UT", "Utah"],
  ["VT", "Vermont"],
  ["VA", "Virginia"],
  ["WA", "Washington"],
  ["WV", "West Virginia"],
  ["WI", "Wisconsin"],
  ["WY", "Wyoming"],
] as const;

const BY_ZONE: readonly [RegExp, Region][] = [
  [/^America\/(Sao_Paulo|Bahia|Fortaleza|Recife|Manaus|Belem)$/, "BR_902"],
  [/^(Europe\/(Moscow|Samara|Volgograd))$/, "RU"],
  [/^Europe\/(Kyiv|Kiev)$/, "UA_868"],
  [/^Europe\//, "EU_868"],
  [/^(Australia\/|Pacific\/(Auckland|Chatham))/, "ANZ"],
  [/^Asia\/(Kolkata|Calcutta)$/, "IN"],
  [/^Asia\/Tokyo$/, "JP"],
  [/^Asia\/Seoul$/, "KR"],
  [/^Asia\/Shanghai$/, "CN"],
  [/^Asia\/Singapore$/, "SG_923"],
  [/^Asia\/Taipei$/, "TW"],
  [/^Asia\/Bangkok$/, "TH"],
];

/** The likely answer, which the person sees and can change. */
export const likelyRegion = (zone: string): Region =>
  BY_ZONE.find(([pattern]) => pattern.test(zone))?.[1] ?? "US";

/** The region of a saved source, from a topic such as msh/EU_868/2/e/LongFast/#. */
export function regionOf(topics: readonly string[]): Region | null {
  const area = topics[0]?.split("/")[1];
  return REGIONS.find(([id]) => id === area)?.[0] ?? null;
}

/** The area of a saved source, from a topic such as msh/US/MI/2/e/LongFast/#. */
export function areaOf(topics: readonly string[]): string {
  const area = topics[0]?.split("/2/e/")[0]?.split("/").slice(2).join("/");
  return area && !/[+#]/.test(area) ? area : "";
}
