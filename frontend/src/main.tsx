import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
// Arc 变量先于业务样式加载，随后由 QuillAgent 全局表面色阶覆盖
import "./components/arc/foundation.css";
import "./theme.css";
// Tailwind 只给 Extend UI 的组件用，颜色指回 Arc 的变量
import "./tailwind.css";
import "./index.css";
import { initAppearance } from "./shell/appearance";
import App from "./App.tsx";

initAppearance();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
