import { importTheme, tokens, type Tokens } from "@ceridianhcm/theme";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "@ceridianhcm/theme/dist/theme.css";
import "@ceridianhcm/components/dist/index.css";
import "./styles/everest-fonts.css";
import "./styles/app.css";

// Writes the official Everest --evr-* tokens onto :root.
importTheme(tokens as Tokens);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
