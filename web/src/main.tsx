import { createRoot } from "react-dom/client";

import "@livekit/components-styles";
import { App } from "./app";
import "./styles.css";

const rootElement = document.getElementById("root");

if (rootElement === null) {
  throw new Error("Root element #root was not found.");
}

createRoot(rootElement).render(<App />);
