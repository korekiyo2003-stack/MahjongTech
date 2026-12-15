import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import "./hud.css";
import { Login } from "./Login";
import { WindowButtons } from "./components/Frame";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Login />
    <WindowButtons />
  </StrictMode>,
);
