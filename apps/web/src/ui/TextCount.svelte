<script lang="ts">
  import { byteLength, countWords } from "../shared/text-limit";

  let {
    id,
    text,
    limit,
    measure = byteLength,
  }: {
    id: string;
    text: string;
    limit: number;
    measure?: (text: string) => number;
  } = $props();

  const used = $derived(countWords(text, limit, measure));
</script>

<!-- The field names this line as its description, so typing does not announce every number. -->
<p {id} class={used.tooLong ? "field-error" : "field-hint"}>{used.text}</p>
