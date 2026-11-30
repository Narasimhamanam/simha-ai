import React from "react";
import ReactDOM from "react-dom/client";
import "./index.css";

const entry = import.meta.env.DEV && location.pathname === "/__ui"
  ? import("./ui/Preview")
  : import("./App");
entry.then(({default: Application}) => {
  ReactDOM.createRoot(document.getElementById("root")).render(<React.StrictMode><Application/></React.StrictMode>);
});
