import "./styles/index.css";
import { mount } from "svelte";
import App from "./App.svelte";
import { startTheme } from "./shared/theme";
import { startUnits } from "./shared/unit-choice";

startTheme();
startUnits();
const target = document.getElementById("app");
if (!target) throw new Error("BunnyUI could not find its mount point.");
mount(App, { target });
