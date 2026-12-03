import { useState } from "react";
import {
  Sparkles,
  Code2,
  BookOpen,
  FileText,
  ImageIcon,
  Globe,
  Rocket,
  
  Zap,
  Check,
  ChevronRight,
  
  ArrowUpRight,
} from "lucide-react";
import SimhaCanvas3D from "../components/3d/SimhaCanvas3D";
import SimhaLogo from "../components/SimhaLogo";
import { formatInr, usePlans } from "../config/plans";

const CAPABILITIES = [
  {
    id: "chat",
    title: "Simha Chat",
    icon: Sparkles,
    color: "var(--primary)",
    tagline: "Natural, nuanced intelligence",
    description: "Multi-turn general conversation built for clarity, precision, and problem-solving without robotic fluff.",
  },
  {
    id: "code",
    title: "Simha Code",
    icon: Code2,
    color: "var(--accent)",
    tagline: "Software architecture & refactoring",
    description: "Generate production-grade code, analyze runtime complexity, debug syntax errors, and refactor architecture.",
  },
  {
    id: "study",
    title: "Simha Study",
    icon: BookOpen,
    color: "var(--primary)",
    tagline: "Academic tutoring & concepts",
    description: "Deep explanations of computer science, mathematics, aptitude prep, and university engineering syllabi.",
  },
  {
    id: "docs",
    title: "Simha Docs",
    icon: FileText,
    color: "var(--accent)",
    tagline: "Vector RAG PDF analysis",
    description: "Upload research papers, technical manuals, or textbooks and extract cited answers directly from your documents.",
  },
  {
    id: "vision",
    title: "Simha Vision",
    icon: ImageIcon,
    color: "var(--accent)",
    tagline: "Multimodal visual reasoning",
    description: "Upload diagrams, terminal logs, or handwritten notes. Simha AI inspects visual features and provides actionable insights.",
  },
  {
    id: "research",
    title: "Simha Research",
    icon: Globe,
    color: "var(--accent)",
    tagline: "Structured URL intelligence",
    description: "Paste any documentation or article URL to extract core takeaways, category metadata, and structured key points.",
  },
  {
    id: "wisdom",
    title: "Simha Wisdom",
    icon: BookOpen,
    color: "var(--accent)",
    tagline: "Reflection with the Bhagavad Gita",
    description: "Explore questions about duty, uncertainty, and perspective through chapter-based readings.",
  },
  {
    id: "productivity",
    title: "Simha Productivity",
    icon: Rocket,
    color: "var(--accent)",
    tagline: "Executive execution & scheduling",
    description: "Draft professional emails with tailored tone and transform natural language prompts into Google Calendar events.",
  },
];

const getFaqs = (monthly, yearly) => [
  {
    q: "What is Simha AI?",
    a: "Simha AI is an intelligent, high-performance multi-agent AI workspace and productivity suite designed for students, software engineers, researchers, and knowledge professionals. It features dynamic routing across specialized domain agents for code, study, document vector analysis, and daily execution.",
  },
  {
    q: "Is Simha AI affiliated with or endorsed by OpenAI?",
    a: "No. Simha AI is an independent software application. It is not affiliated with, sponsored by, or endorsed by OpenAI, Google, or Anthropic. We use licensed commercial foundation models through high-speed server inference infrastructure.",
  },
  {
    q: "How do Simha Pro plans work?",
    a: `Simha Pro offers fixed-duration access without auto-renewal: ${monthly.name} (${formatInr(monthly.amount)} for ${monthly.days} days) and ${yearly.name} (${formatInr(yearly.amount)} for ${yearly.days} days). You get 100 daily messages, up to 20 document uploads, and full Agent Mode access.`,
  },
  {
    q: "What happens when my Pro pass expires?",
    a: "Your account automatically transitions back to the Free plan. We never delete your chats, documents, or profile data. You can renew monthly or yearly whenever you choose.",
  },
  {
    q: "Which payment methods are supported?",
    a: "We support instant, server-verified payments via Razorpay Checkout, including UPI, cards, and net banking.",
  },
];

export default function LandingPage({ onStartFree, onGetPass, onOpenLegal }) {
  const [openFaq, setOpenFaq] = useState(null);
  const plans = usePlans();
  const monthly = plans.monthly;
  const yearly = plans.yearly;
  const FAQS = getFaqs(monthly, yearly);

  return (
    <div className="min-h-screen flex flex-col bg-[var(--bg)] text-[var(--text)] selection:bg-[rgb(var(--primary-rgb)/0.2)] selection:text-[var(--primary)] overflow-x-hidden">
      
      {/* ── TOP NAVIGATION ── */}
      <header className="sticky top-0 z-40 w-full border-b border-[var(--border)] bg-[var(--bg)]/80 backdrop-blur-xl">
        <div className="max-w-6xl mx-auto px-6 h-16 flex items-center justify-between">
          <SimhaLogo size="sm" showWordmark={true} showTagline={false} />

          <div className="flex items-center gap-3">
            <button
              onClick={onGetPass}
              className="text-xs font-semibold px-3 py-1.5 rounded-lg text-[var(--text)] hover:text-[var(--text)] transition"
            >
              Pricing ({formatInr(monthly.amount)})
            </button>
            <button
              onClick={onStartFree}
              className="btn-simha !py-2 !px-4 text-xs font-bold"
            >
              Start Free
            </button>
          </div>
        </div>
      </header>

      {/* ── HERO SECTION ── */}
      <section className="relative pt-12 pb-20 px-6 overflow-hidden">
        <div className="max-w-5xl mx-auto flex flex-col items-center text-center relative z-10">
          
          {/* Badge */}
          <div className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full border border-[var(--border)] bg-[var(--surface)] text-xs font-medium text-[var(--primary)] mb-6 shadow-sm">
            <span className="w-1.5 h-1.5 rounded-full bg-[var(--primary)] animate-pulse" />
            <span>Independent AI Workspace — Multi-Agent Suite</span>
          </div>

          {/* Headline */}
          <h1 className="text-4xl sm:text-6xl lg:text-7xl font-black tracking-tight leading-[1.08] mb-6 max-w-3xl">
            Simha AI <br />
            <span className="text-simha-gradient">Your Intelligent Multi-Agent Platform.</span>
          </h1>

          {/* Subtitle */}
          <p className="text-sm sm:text-base text-[var(--text)] max-w-2xl leading-relaxed mb-8">
            Chat, code, study, analyze documents, understand images, and get more done with Simha AI.
            High-speed multi-agent intelligence engineered for modern productivity.
          </p>

          {/* CTAs */}
          <div className="flex flex-col sm:flex-row items-center gap-3 w-full max-w-md justify-center mb-10">
            <button
              onClick={onStartFree}
              className="btn-simha w-full sm:w-auto px-7 py-3 text-sm font-bold flex items-center justify-center gap-2 shadow-lg shadow-[var(--primary-glow)]"
            >
              <span>Start Free</span>
              <ChevronRight size={15} />
            </button>
            <button
              onClick={onGetPass}
              className="w-full sm:w-auto px-6 py-3 rounded-xl border border-[var(--border)] bg-[var(--surface)] hover:border-[var(--border-strong)] text-xs font-semibold text-[var(--text)] flex items-center justify-center gap-2 transition"
            >
              <Zap size={14} className="text-[var(--primary)]" />
              <span>Upgrade to {monthly.name} — {formatInr(monthly.amount)}</span>
            </button>
          </div>

          {/* 3D Visual Simha Guardian */}
          <div className="w-full max-w-xl h-64 sm:h-72 my-2">
            <SimhaCanvas3D mode="login" />
          </div>

          {/* Transparency Disclaimer Pill */}
          <div className="mt-4 p-3 rounded-xl border border-[var(--border)] bg-[rgb(var(--text-rgb)/0.02)] max-w-xl text-[11px] text-[var(--muted)] leading-relaxed">
            <strong className="text-[var(--text)]">Legal Notice:</strong> Simha AI is an independent AI application and is not affiliated with or endorsed by OpenAI, Google, or Anthropic.
          </div>
        </div>
      </section>

      {/* ── CAPABILITIES GRID ── */}
      <section className="py-20 px-6 border-t border-[var(--border)] bg-[var(--surface)]/50">
        <div className="max-w-6xl mx-auto">
          <div className="text-center max-w-2xl mx-auto mb-14">
            <h2 className="text-2xl sm:text-4xl font-extrabold tracking-tight mb-3">
              One Workspace. Eight Agents.
            </h2>
            <p className="text-xs sm:text-sm text-[var(--muted)]">
              No generic responses. Every query is dynamically routed to the domain-optimized Simha agent.
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
            {CAPABILITIES.map((cap) => {
              const Icon = cap.icon;
              return (
                <div
                  key={cap.id}
                  className="float-card p-6 flex flex-col justify-between"
                >
                  <div>
                    <div
                      className="w-10 h-10 rounded-xl flex items-center justify-center mb-4"
                      style={{
                        background: `color-mix(in srgb, ${cap.color} 8%, transparent)`,
                        border: `1px solid color-mix(in srgb, ${cap.color} 21%, transparent)`,
                      }}
                    >
                      <Icon size={20} style={{ color: cap.color }} />
                    </div>
                    <h3 className="text-base font-bold text-[var(--text)] mb-1">
                      {cap.title}
                    </h3>
                    <p className="text-xs font-semibold mb-3" style={{ color: cap.color }}>
                      {cap.tagline}
                    </p>
                    <p className="text-xs text-[var(--muted)] leading-relaxed">
                      {cap.description}
                    </p>
                  </div>

                  <div className="mt-6 pt-4 border-t border-[var(--border)] flex items-center justify-between">
                    <span className="text-[11px] text-[var(--muted)]">Included in Simha AI</span>
                    <button
                      onClick={onStartFree}
                      className="text-xs font-bold text-[var(--primary)] hover:underline inline-flex items-center gap-1"
                    >
                      Try agent <ArrowUpRight size={12} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* ── PRICING SECTION ── */}
      <section className="py-20 px-6 border-t border-[var(--border)]" id="pricing">
        <div className="max-w-4xl mx-auto text-center">
          <h2 className="text-2xl sm:text-4xl font-extrabold tracking-tight mb-3">
            Simple, Transparent, Honest Pricing
          </h2>
          <p className="text-xs sm:text-sm text-[var(--muted)] mb-12 max-w-lg mx-auto">
            No recurring hidden subscriptions. No inflated fake prices. Just pure, powerful AI.
          </p>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-6 text-left">
            {/* Free Plan */}
            <div className="glass-panel p-8 flex flex-col justify-between border-[var(--border)]">
              <div>
                <div className="flex items-center justify-between mb-4">
                  <h3 className="text-lg font-bold text-[var(--text)]">Simha Free</h3>
                  <span className="text-xs px-2.5 py-1 rounded-full border border-[var(--border)] text-[var(--muted)]">
                    Default
                  </span>
                </div>
                <div className="flex items-baseline gap-1 mb-6">
                  <span className="text-4xl font-black">₹0</span>
                  <span className="text-xs text-[var(--muted)]">/ forever</span>
                </div>
                <ul className="space-y-3 text-xs text-[var(--text)] mb-8">
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>10 daily AI messages</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>2 PDF document uploads per day</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>Simha Chat, Code & Study access</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>Persistent chat history</span>
                  </li>
                </ul>
              </div>
              <button
                onClick={onStartFree}
                className="btn-ghost w-full !py-2.5 text-xs font-bold"
              >
                Use Free Version
              </button>
            </div>

            {/* Simha Pro (Monthly & Yearly) */}
            <div className="glass-panel p-8 flex flex-col justify-between border-[var(--primary)] relative shadow-xl shadow-[var(--primary-glow)]">
              <div className="absolute -top-3 right-6 px-3 py-1 rounded-full bg-gradient-to-r from-[var(--primary)] to-[var(--accent)] text-[10px] font-black text-[var(--bg)] uppercase tracking-wider">
                Simha Pro
              </div>

              <div>
                <div className="flex items-center justify-between mb-4">
                  <h3 className="text-lg font-bold text-[var(--text)]">{monthly.name}</h3>
                  <span className="text-xs px-2.5 py-1 rounded-full bg-[var(--primary-glow)] text-[var(--primary)] font-bold">
                    {monthly.days} Days Access
                  </span>
                </div>
                <div className="flex items-baseline gap-1 mb-2">
                  <span className="text-4xl font-black text-simha-gradient">{formatInr(monthly.amount)}</span>
                  <span className="text-xs text-[var(--muted)]">/ {monthly.days} days</span>
                </div>
                <p className="text-xs text-[var(--muted)] mb-6">
                  Or save with {yearly.name}: {formatInr(yearly.amount)} / {yearly.days} days
                </p>
                <ul className="space-y-3 text-xs text-[var(--text)] mb-8">
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span className="font-semibold text-[var(--text)]">Agent Mode (résumé, outreach queue, Calendar)</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>100 daily AI messages &amp; 20 document uploads/day</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>URL Research, Email Composer &amp; AI Scheduler</span>
                  </li>
                  <li className="flex items-center gap-2.5">
                    <Check size={14} className="text-[var(--primary)] shrink-0" />
                    <span>Razorpay Checkout (UPI, Cards, Netbanking)</span>
                  </li>
                </ul>
              </div>

              <button
                onClick={onGetPass}
                className="btn-simha w-full !py-3 text-xs font-bold"
              >
                Choose Simha Pro — From {formatInr(monthly.amount)}
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* ── FAQS ── */}
      <section className="py-20 px-6 border-t border-[var(--border)] bg-[var(--surface)]/30">
        <div className="max-w-3xl mx-auto">
          <div className="text-center mb-12">
            <h2 className="text-2xl sm:text-3xl font-extrabold tracking-tight mb-2">
              Frequently Asked Questions
            </h2>
            <p className="text-xs text-[var(--muted)]">Everything you need to know about Simha AI</p>
          </div>

          <div className="space-y-3">
            {FAQS.map((faq, i) => (
              <div
                key={i}
                onClick={() => setOpenFaq(openFaq === i ? null : i)}
                className="glass-panel p-4 cursor-pointer transition-all"
              >
                <div className="flex items-center justify-between text-xs font-bold">
                  <span>{faq.q}</span>
                  <span className="text-[var(--primary)] text-sm">{openFaq === i ? "−" : "+"}</span>
                </div>
                {openFaq === i && (
                  <p className="mt-3 text-xs text-[var(--muted)] leading-relaxed border-t border-[var(--border)] pt-3">
                    {faq.a}
                  </p>
                )}
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* ── FOOTER & LEGAL DISCLAIMER ── */}
      <footer className="mt-auto py-12 px-6 border-t border-[var(--border)] bg-[var(--bg)] text-xs text-[var(--muted)]">
        <div className="max-w-6xl mx-auto flex flex-col md:flex-row items-center justify-between gap-6">
          <SimhaLogo size="xs" showWordmark={true} showTagline={false} />

          <div className="flex items-center gap-6 text-[11px]">
            <button onClick={() => onOpenLegal("terms")} className="hover:text-[var(--text)] transition">Terms of Service</button>
            <button onClick={() => onOpenLegal("privacy")} className="hover:text-[var(--text)] transition">Privacy Policy</button>
            <button onClick={() => onOpenLegal("refund")} className="hover:text-[var(--text)] transition">Refund Policy</button>
            <button onClick={() => onOpenLegal("disclaimer")} className="hover:text-[var(--text)] transition">AI Disclaimer</button>
          </div>

          <p className="text-[11px]">
            © {new Date().getFullYear()} Simha AI. All rights reserved.
          </p>
        </div>

        <div className="max-w-6xl mx-auto mt-6 pt-6 border-t border-[var(--border)] text-[10px] text-center text-[var(--muted)] leading-relaxed">
          <strong>Notice:</strong> Simha AI is an independent AI software platform. It is not affiliated with, authorized by, endorsed by, or in any way officially connected with OpenAI, Google, Anthropic, or any of their subsidiaries or affiliates.
        </div>
      </footer>
    </div>
  );
}
