import {useState} from "react";
import {Search, Compass, Check} from "lucide-react";
import SimhaLogo from "../components/SimhaLogo";
import {useTheme} from "../context/useTheme";
import {palettes,modes} from "../styles/themes";
import {Button,IconButton,Input,Textarea,Select,Switch,Tabs,Badge,Chip,Card,Tooltip,Toast,Skeleton,Avatar,Kbd,Divider,EmptyState,FeedbackDemo} from "./index";
import "./gallery.css";

export default function Gallery(){
 const {palette,setPalette,preference,setTheme}=useTheme();
 const [enabled,setEnabled]=useState(true);
 const name=palettes.find(([key])=>key===palette)[1];
 return <main className="gallery"><header><SimhaLogo showTagline={false}/><span>Design system</span></header>
 <section className="gallery-intro"><div><h1>{name}</h1><p>Workspace appearance and component library</p></div><div className="gallery-swatch" aria-hidden="true"><i/><i/><i/></div></section>
 <nav aria-label="Preview appearance"><Tabs label="Palette" options={palettes} value={palette} onChange={setPalette}/><Tabs label="Mode" options={modes} value={preference} onChange={setTheme}/></nav>
 <div className="gallery-grid"><Card><h2>Actions</h2><div className="examples"><Button variant="primary">New workspace</Button><Button>View history</Button><Tooltip label="Search"><IconButton label="Search"><Search size={18}/></IconButton></Tooltip></div><Divider/><div className="examples"><Button disabled>Disabled</Button><Button loading>Saving</Button><Button variant="danger">Delete</Button></div></Card>
 <Card><h2>Workspace</h2><div className="examples"><Avatar name="Simha AI"/><strong>Research notes</strong><Badge>Ready</Badge></div><Divider/><div className="examples"><Chip><Compass size={16}/> Research</Chip><Kbd>⌘ K</Kbd><Switch checked={enabled} onChange={setEnabled} label="Show sources"/></div></Card>
 <Card><h2>Fields</h2><label>Workspace name<Input defaultValue="Research notes"/></label><label>Response style<Select defaultValue="Concise"><option>Concise</option><option>Detailed</option></Select></label><label>Instructions<Textarea placeholder="Add a preference"/></label></Card>
 <Card><h2>Feedback</h2><Toast><Check size={16}/> Preferences saved</Toast><Divider/><EmptyState title="No documents yet">Uploaded documents appear here.</EmptyState><Divider/><Skeleton/><Divider/><FeedbackDemo/></Card></div></main>;
}
