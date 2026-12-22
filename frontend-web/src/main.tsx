import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles/enterprise.css";

// 旧书签也必须通过院内会话校验，禁止打开免登录原型。
if (/^\/prototype(?:\/|$)/.test(location.pathname)) {
  history.replaceState(null, "", location.pathname.replace(/^\/prototype/, "/research") + location.search);
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
