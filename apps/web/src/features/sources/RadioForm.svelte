<script lang="ts">
  import { type ComponentProps, onMount, untrack } from "svelte";
  import type { DirectSource } from "../../shared/direct-sources-api";
  import { radioSetupApi } from "../../shared/radio-setup-api";
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import type { Option } from "../../shared/suggest";
  import Field from "../../ui/Field.svelte";
  import PickField from "../../ui/PickField.svelte";
  import PortAndEncryption from "./PortAndEncryption.svelte";
  import {
    BAUDRATES,
    radioBody,
    radioDraft,
    radioProblems,
    type RadioSource,
    type Role,
    type Transport,
    transportsOf,
  } from "./radio-form";
  import RadioIdField from "./RadioIdField.svelte";
  import SourceForm from "./SourceForm.svelte";
  import type { RadioKind } from "./source-item";

  let {
    kind,
    source,
    networks,
    canCommand,
    ...rest
  }: {
    kind: RadioKind;
    source: RadioSource | null;
    /** The account has the radio:command permission. */
    canCommand: boolean;
  } & Pick<
    ComponentProps<typeof SourceForm>,
    "networks" | "oncreatednetwork" | "onsaved" | "onclose"
  > = $props();

  let draft = $state(untrack(() => radioDraft(kind, source, networks)));
  const meshcore = $derived(kind === "meshcore");
  /** The saved settings or the answers let the radio send over MQTT. */
  const sends = $derived.by(() => {
    if (meshcore || !source) return false;
    const { settings } = source as DirectSource;
    return Boolean(
      settings.mqtt_command_radio ||
      settings.mqtt_proxy_enabled ||
      draft.commandRadio ||
      draft.proxy,
    );
  });

  const ROLES: { value: Role; label: string }[] = [
    { value: "companion", label: "Companion radio, used with an app" },
    { value: "repeater_log", label: "Repeater, with its packet log" },
    { value: "repeater_status", label: "Repeater, status only" },
  ];
  const WAYS: Record<
    Transport,
    { label: string; address: string; hint: string }
  > = {
    serial: {
      label: "USB cable",
      address: "USB port",
      hint: "Its path on the computer that runs BunnyUI, such as /dev/serial/by-id/…",
    },
    tcp: {
      label: "Wi-Fi or network",
      address: "Address",
      hint: "Its address in your network, such as 192.168.1.20",
    },
    ble: {
      label: "Bluetooth",
      address: "Bluetooth address",
      hint: "Such as AA:BB:CC:DD:EE:FF. First pair the radio in the Bluetooth settings of the computer that runs BunnyUI.",
    },
  };
  const way = $derived(WAYS[draft.transport]);
  /** The USB ports that hold a radio now. Unset while nobody could look. */
  let ports = $state.raw<Option[]>();
  onMount(() => {
    const controller = new AbortController();
    radioSetupApi.search("serial", controller.signal).then(
      ({ radios }) => {
        ports = radios?.map(({ endpoint, name }) => [endpoint, name]);
      },
      () => undefined,
    );
    return () => controller.abort();
  });
</script>

<SourceForm
  title={source
    ? "Change settings"
    : meshcore
      ? "New MeshCore radio"
      : "New Meshtastic radio"}
  {kind}
  {source}
  {networks}
  bind:draft
  more={source && !meshcore && canCommand
    ? "Advanced: the radio's own MQTT, connection, and mesh group"
    : "Advanced: connection and mesh group"}
  check={() => radioProblems(kind, draft)}
  body={() => radioBody(kind, draft, source)}
  blocked={sends && !canCommand
    ? "BunnyUI may send over this radio's own MQTT. To change these settings, your account also needs permission to send radio commands."
    : ""}
  {...rest}
>
  {#snippet children(problems)}
    {#if meshcore}
      <ChoiceGroup
        legend="What is it?"
        options={ROLES}
        value={draft.role}
        onchange={(role) => {
          draft.role = role;
          if (!transportsOf(kind, role).includes(draft.transport))
            draft.transport = "serial";
        }}
      />
    {/if}
    <ChoiceGroup
      legend="How is it connected?"
      options={transportsOf(kind, draft.role).map((value) => ({
        value,
        label: WAYS[value].label,
      }))}
      hint={source
        ? ""
        : "A radio that you reach only through another radio needs no connection. Find it under All radios."}
      value={draft.transport}
      onchange={(transport) => {
        draft.transport = transport;
      }}
    />
    <PickField
      id="radio-address"
      label={way.address}
      hint={way.hint}
      bind:value={draft.endpoint}
      options={(draft.transport === "serial" && ports) || []}
      unlisted={draft.transport === "serial" && ports
        ? "No radio is plugged in there now."
        : ""}
      required
      maxlength={512}
      error={problems.endpoint}
    />
    {#if meshcore}
      <Field
        id="radio-identity"
        label="Public key"
        hint="64 characters. The app for the radio shows it. BunnyUI uses the radio only if this key answers."
        bind:value={draft.identity}
        required
        autocomplete="off"
        maxlength={80}
        error={problems.identity}
      />
    {:else}
      <RadioIdField
        id="radio-identity"
        label="Radio ID"
        hint="Such as !1234abcd. BunnyUI uses the radio only if this ID answers."
        bind:value={draft.identity}
        maxlength={20}
        error={problems.identity}
      />
    {/if}
  {/snippet}
  {#snippet advanced(problems)}
    {#if draft.transport === "tcp"}
      <Field
        id="radio-port"
        label="Port"
        bind:value={draft.port}
        maxlength={5}
        error={problems.port}
      />
    {:else if draft.transport === "serial"}
      <div class="ui-field">
        <label for="radio-speed">Speed of the USB connection</label><select
          id="radio-speed"
          aria-describedby="radio-speed-hint"
          bind:value={draft.baudrate}
        >
          {#each BAUDRATES as rate (rate)}<option value={rate}>
              {rate} baud
            </option>{/each}
        </select>
        <p class="field-hint" id="radio-speed-hint">
          Almost every radio uses 115200.
        </p>
      </div>
    {/if}
    <Field
      id="radio-handshake"
      label="Longest wait for the radio to answer, in seconds"
      hint="Applies to the first connection and to each later check. After that, BunnyUI reconnects."
      bind:value={draft.handshake}
      maxlength={6}
      error={problems.handshake}
    />
    <Field
      id="radio-operation"
      label="Longest wait for one request, in seconds"
      hint="For everything that BunnyUI reads from the radio or gives to it."
      bind:value={draft.operation}
      maxlength={6}
      error={problems.operation}
    />
    {#if source && !meshcore && canCommand}
      <fieldset class="source-fieldset">
        <legend>The radio's own MQTT</legend>
        <p class="field-hint">
          This is the MQTT module inside the radio, which you turn on in the
          Meshtastic app. It is not an MQTT server that you add to BunnyUI. That
          one only listens. Through the radio, BunnyUI can also send.
        </p>
        <label class="ui-check">
          <input
            type="checkbox"
            bind:checked={draft.commandRadio}
            aria-describedby="radio-mqtt-requests"
          />
          Send traceroutes and requests over the radio's MQTT
        </label>
        <p class="field-hint" id="radio-mqtt-requests">
          Reaches radios that you hear only over MQTT. In the Meshtastic app,
          the radio needs MQTT with encryption on, and a channel with uplink and
          downlink on.
        </p>
        <label class="ui-check">
          <input
            type="checkbox"
            bind:checked={draft.proxy}
            aria-describedby="radio-mqtt-proxy"
          />
          Be the MQTT Client Proxy of this radio
        </label>
        <p class="field-hint" id="radio-mqtt-proxy">
          Only for a radio without Wi-Fi. BunnyUI then connects to the MQTT
          server for the radio, as the phone app does. In the Meshtastic app,
          the radio needs MQTT and MQTT Client Proxy on.
        </p>
        {#if draft.proxy}
          <Field
            id="radio-broker"
            label="Server"
            hint="The same server and port as in the MQTT settings of the radio. Otherwise, BunnyUI does not connect."
            bind:value={draft.broker}
            maxlength={253}
            autocomplete="off"
            error={problems.broker}
          />
          <PortAndEncryption
            id="radio-broker-port"
            label="Require encryption"
            bind:port={draft.brokerPort}
            bind:encrypted={draft.proxyEncrypted}
            error={problems.brokerPort}
          />
        {/if}
      </fieldset>
    {/if}
  {/snippet}
</SourceForm>
