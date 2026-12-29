import { mount } from "svelte";
import App from "./App.svelte";
import { applyTokens } from "./tokens";
import "./styles/base.css";

applyTokens();

const target = document.getElementById("app");
if (!target) throw new Error("The application mount point is missing.");

mount(App, { target });
