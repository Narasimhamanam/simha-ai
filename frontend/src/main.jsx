import { ThemeProvider } from "./context/ThemeContext";
import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./index.css";

const Gallery = import.meta.env.DEV && location.pathname === "/__ui"
  ? React.lazy(() => import("./ui/Gallery"))
  : null;

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    {Gallery ? <React.Suspense fallback={null}><GalleryPreview component={Gallery}/></React.Suspense> : <App />}
  </React.StrictMode>,
);

function GalleryPreview({component: Component}) {return <ThemeProvider><Component/></ThemeProvider>;}
