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
  const count = $derived(countWords(text, limit, measure));
</script>

<!-- The field names this line as its description, so typing does not announce every number. -->
<p {id} class={count.tooLong ? "field-error" : "field-hint"}>{count.text}</p>
