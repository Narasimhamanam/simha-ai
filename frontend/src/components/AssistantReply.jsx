import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Prism as SyntaxHighlighter } from "react-syntax-highlighter";
import { oneDark } from "react-syntax-highlighter/dist/esm/styles/prism";

import { useEffect, useRef, useState } from "react";

function CodeBlock({ node }) {
  const element = node.children[0];
  const language = element.properties?.className?.find(name => name.startsWith("language-"))?.slice(9);
  const source = element.children.map(child => child.value).join("").replace(/\n$/, "");
  const [feedback, setFeedback] = useState("Copy code");
  const timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(source);
      setFeedback("Copied");
    } catch {
      setFeedback("Copy failed");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setFeedback("Copy code"), 2000);
  }

  return (
    <div className="reply-code">
      <div className="reply-code-toolbar">
        <span>{language || "Plain text"}</span>
        <button type="button" onClick={copy} aria-live="polite">{feedback}</button>
      </div>
      <SyntaxHighlighter language={language || "text"} style={oneDark}
        customStyle={{ margin: 0, background: "transparent", padding: "1rem", fontSize: "0.875rem" }}>
        {source}
      </SyntaxHighlighter>
    </div>
  );
}

const components = {
  pre: CodeBlock,
  table: ({ children }) => <div className="markdown-table-wrapper"><table>{children}</table></div>,
};

export default function AssistantReply({ children }) {
  return (
    <div className="markdown-content assistant-reply">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{children}</ReactMarkdown>
    </div>
  );
}
