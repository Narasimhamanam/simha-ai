import { useTheme } from "../context/useTheme";
import { Tabs } from "./index";
import { palettes, modes } from "../styles/themes";
export default function Appearance(){const {palette,setPalette,preference,setTheme}=useTheme();return <section aria-label="Appearance"><h2>Appearance</h2><p>Color palette</p><Tabs label="Color palette" options={palettes} value={palette} onChange={setPalette}/><p>Display mode</p><Tabs label="Display mode" options={modes} value={preference} onChange={setTheme}/></section>;}
