# Use Ask and Calculated facts

The **Ask** page offers local calculations about your mesh and optional written explanations from an AI provider. For a local calculation, open **Calculated facts** from **Ask**. Choose a comparison, link, or weather view and read the time range, available observations, and any gaps.

## Ask about a radio, link, or period

1. Open **Ask** to start a question about the mesh, or select **Ask AI about this** under **More about this radio** or **Advanced connection details** to carry that selection into the question.
2. Enter your question. Open **Advanced: what Ask reads and sends** to check the scope and **Period**.
3. Select **Show what would be sent** to inspect the first request before sending it. The preview uses filtered question text and calculated facts. A model may request further calculated facts while it works.
4. Select **Ask** when you're ready. Follow the fact references in the answer to check the numbers and the scope behind a claim.

For example, ask **Which links got weaker this week?** Open the cited facts to check the time range, signal readings, and number of observations for a link.

An administrator configures the optional AI provider and spending limits under **Settings → AI and weather**. Follow the [analysis reference](../../backend/ANALYSIS.md#what-leaves-bunnyui) for provider policy and exactly what is sent.

## Compare weather and mesh history

Under **Settings → AI and weather**, turn weather on and choose **Add a place**. BunnyUI rounds the location before requesting data from Open-Meteo. You can use weather without configuring an AI provider.

For example, open a link that weakened and select **Ask AI about this** to carry the link into Ask. Open **Calculated facts**, choose **Weather**, set the **Period**, and select **Calculate**. Compare the signal and precipitation over the same time range and check for gaps in the records.

[Back to the user guide](README.md) · [Mesh analysis and weather reference](../../backend/ANALYSIS.md)
