import { ThemeProvider } from "./context/ThemeContext";
import React from "react";
import ReactDOM from "react-dom/client";

const App = React.lazy(() => import("./App"));
import "./index.css";

const Gallery = import.meta.env.DEV && location.pathname === "/__ui"
  ? React.lazy(() => import("./ui/Gallery"))
  : null;

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    {Gallery ? <React.Suspense fallback={null}><GalleryPreview component={Gallery}/></React.Suspense> : <React.Suspense fallback={null}><App /></React.Suspense>}
  </React.StrictMode>,
);

function GalleryPreview({component: Component}) {return <ThemeProvider><Component/></ThemeProvider>;}
