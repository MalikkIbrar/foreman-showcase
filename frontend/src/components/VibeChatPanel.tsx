import { useState, useRef, useEffect } from 'react';
import { Send, Brain, Zap, DollarSign, Terminal, Eye, Code2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Badge } from '@/components/ui/badge';

export interface Message {
  id: string;
  role: 'user' | 'brain' | 'system' | 'thought' | 'terminal';
  content: string;
  timestamp: Date;
  // For thought_stream: which worker is talking
  worker?: 'brain' | 'coder' | 'reviewer' | string;
  // For terminal_stream
  command?: string;
  exitCode?: number;
}

interface VibeChatPanelProps {
  sessionId: string | null;
  sessionState: string;
  costUsd: number;
  onSendMessage: (message: string) => void;
  onNewProject: (description: string) => void;
  onSkipRequirements?: () => void;
  messages: Message[];
  awaitingRequirements?: boolean;
  streamingToken?: string;
  activeWorkers?: string[];
}

// Worker tag config — each worker gets a distinct color + icon label
const WORKER_TAG: Record<string, { label: string; color: string }> = {
  brain:    { label: '🧠 Brain',    color: 'text-violet-400' },
  coder:    { label: '🛠️ Coder',    color: 'text-blue-400' },
  reviewer: { label: '🔍 Reviewer', color: 'text-amber-400' },
};

function getWorkerTag(worker?: string) {
  if (!worker) return null;
  return WORKER_TAG[worker] ?? { label: `⚙️ ${worker}`, color: 'text-slate-400' };
}

// Detect worker from thought_stream message prefix
function detectWorker(content: string): string | undefined {
  if (content.startsWith('🧠')) return 'brain';
  if (content.startsWith('🛠️') || content.startsWith('🛠')) return 'coder';
  if (content.startsWith('🔍')) return 'reviewer';
  if (content.startsWith('🚨')) return 'reviewer';
  return undefined;
}

export function VibeChatPanel({
  sessionId,
  sessionState,
  costUsd,
  onSendMessage,
  onNewProject,
  onSkipRequirements,
  messages,
  awaitingRequirements = false,
  streamingToken = '',
  activeWorkers = [],
}: VibeChatPanelProps) {
  const [input, setInput] = useState('');
  const [isStarting, setIsStarting] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  // Reset isStarting when session is created or cleared
  useEffect(() => {
    if (sessionId) setIsStarting(false);
    if (!sessionId) { setIsStarting(false); setInput(''); }
  }, [sessionId]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim()) return;
    const text = input.trim();
    setInput('');
    if (!sessionId) {
      setIsStarting(true);
      onNewProject(text);
    } else {
      onSendMessage(text);
    }
  };

  const isBuilding = sessionState === 'EXECUTING' || sessionState === 'ARCHITECTING' || sessionState === 'ARCHITECTURE_REVIEW';
  const isComplete = sessionState === 'COMPLETED';
  const isFailed = sessionState === 'FAILED';

  return (
    <div className="flex flex-col h-full bg-background border-r border-border">
      {/* Header */}
      <div className="h-14 flex items-center justify-between px-4 border-b border-border shrink-0">
        <div className="flex items-center gap-2">
          <Brain className="w-4 h-4 text-primary" />
          <span className="text-sm font-semibold">Vibe Chat</span>
          {sessionState && sessionState !== 'IDLE' && (
            <Badge
              variant={isComplete ? 'default' : isFailed ? 'destructive' : 'secondary'}
              className="text-xs"
            >
              {sessionState}
            </Badge>
          )}
        </div>
        <div className="flex items-center gap-1 text-xs text-muted-foreground">
          <DollarSign className="w-3 h-3" />
          <span className="font-mono">{costUsd.toFixed(4)}</span>
        </div>
      </div>

      {/* Messages */}
      <ScrollArea className="flex-1 px-3 py-4" ref={scrollRef as any}>
        <div className="space-y-2">
          {messages.length === 0 && (
            <div className="text-center text-muted-foreground text-sm py-12 px-4">
              <Brain className="w-10 h-10 mx-auto mb-3 opacity-30" />
              <p className="font-medium mb-1">What do you want to build?</p>
              <p className="text-xs opacity-70">
                Describe your project and FOREMAN will build it autonomously.
              </p>
            </div>
          )}

          {messages.map((msg) => {
            // ── Terminal block ──────────────────────────────────────────────
            if (msg.role === 'terminal') {
              const failed = msg.exitCode !== undefined && msg.exitCode !== 0;
              return (
                <div key={msg.id} className="rounded-lg overflow-hidden border border-border/60 text-xs font-mono">
                  {/* Terminal header bar */}
                  <div className={`flex items-center gap-2 px-3 py-1.5 ${failed ? 'bg-red-950/60' : 'bg-zinc-900'}`}>
                    <Terminal className="w-3 h-3 text-zinc-400 shrink-0" />
                    <span className="text-zinc-300 truncate flex-1">{msg.command}</span>
                    {msg.exitCode !== undefined && (
                      <span className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] font-bold ${failed ? 'bg-red-700 text-red-100' : 'bg-green-800 text-green-100'}`}>
                        exit {msg.exitCode}
                      </span>
                    )}
                  </div>
                  {/* Output */}
                  {msg.content && (
                    <pre className="bg-zinc-950 text-zinc-300 px-3 py-2 overflow-x-auto whitespace-pre-wrap break-all max-h-40 overflow-y-auto leading-relaxed">
                      {msg.content}
                    </pre>
                  )}
                </div>
              );
            }

            // ── Thought stream (worker chatter) ─────────────────────────────
            if (msg.role === 'thought') {
              const worker = msg.worker ?? detectWorker(msg.content);
              const tag = getWorkerTag(worker);
              const isError = msg.content.startsWith('🚨') || msg.content.includes('Circuit breaker');
              return (
                <div key={msg.id} className={`flex flex-col gap-0.5 rounded-lg px-3 py-2 border text-xs font-mono
                  ${isError
                    ? 'bg-red-500/10 border-red-500/20 text-red-400'
                    : 'bg-yellow-500/8 border-yellow-500/15 text-yellow-300/80'
                  }`}>
                  {tag && (
                    <span className={`font-semibold text-[11px] ${tag.color}`}>{tag.label}</span>
                  )}
                  <span className="leading-relaxed">{msg.content}</span>
                </div>
              );
            }

            // ── System message ───────────────────────────────────────────────
            if (msg.role === 'system') {
              return (
                <div key={msg.id} className="flex flex-col gap-0.5">
                  <div className="bg-blue-500/10 border border-blue-500/20 text-blue-400 text-xs mx-2 rounded-lg px-3 py-1.5 text-center">
                    {msg.content}
                  </div>
                  <span className="text-xs text-muted-foreground px-2 text-center">
                    {msg.timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  </span>
                </div>
              );
            }

            // ── User / Brain messages ────────────────────────────────────────
            const isUser = msg.role === 'user';
            return (
              <div key={msg.id} className="flex flex-col gap-0.5">
                {!isUser && (
                  <div className="flex items-center gap-1 ml-1 mb-0.5">
                    <Brain className="w-3 h-3 text-primary" />
                    <span className="text-xs text-primary font-medium">Brain</span>
                  </div>
                )}
                <div className={`px-3 py-2 text-sm rounded-2xl ${
                  isUser
                    ? 'bg-primary text-primary-foreground ml-8 rounded-tr-sm'
                    : 'bg-muted mr-8 rounded-tl-sm'
                }`}>
                  {msg.content}
                </div>
                <span className={`text-xs text-muted-foreground px-1 ${isUser ? 'text-right' : ''}`}>
                  {msg.timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                </span>
              </div>
            );
          })}

          {isStarting && !sessionId && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground px-2">
              <div className="w-2 h-2 rounded-full bg-primary animate-pulse" />
              Starting build...
            </div>
          )}

          {/* Live token stream — shows while LLM is generating */}
          {streamingToken && (
            <div className="rounded-lg border border-violet-500/20 bg-violet-500/8 px-3 py-2 text-xs font-mono text-violet-300/80 leading-relaxed">
              <div className="flex items-center gap-1.5 mb-1">
                <div className="w-1.5 h-1.5 rounded-full bg-violet-400 animate-pulse" />
                <span className="text-violet-400 font-semibold text-[11px]">🧠 Thinking...</span>
              </div>
              <span className="opacity-80">{streamingToken}</span>
              <span className="animate-pulse">▋</span>
            </div>
          )}

          {/* Active workers pulse — shows when workers are running but no tokens yet */}
          {activeWorkers.length > 0 && !streamingToken && (
            <div className="flex items-center gap-2 px-2 py-1">
              <div className="flex gap-0.5">
                <div className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce" style={{animationDelay:'0ms'}} />
                <div className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce" style={{animationDelay:'150ms'}} />
                <div className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-bounce" style={{animationDelay:'300ms'}} />
              </div>
              <span className="text-xs text-blue-400 font-mono">
                {activeWorkers.length} worker{activeWorkers.length > 1 ? 's' : ''} coding...
              </span>
            </div>
          )}
        </div>
      </ScrollArea>

      {/* Input */}
      <div className="p-3 border-t border-border shrink-0">
        {awaitingRequirements && (
          <div className="mb-2 flex items-center justify-between bg-violet-500/10 border border-violet-500/20 rounded-lg px-3 py-2">
            <span className="text-xs text-violet-400 font-medium">Brain is waiting for your answers</span>
            <button
              className="text-xs text-muted-foreground hover:text-foreground underline ml-2 shrink-0"
              onClick={() => onSkipRequirements?.()}
            >
              Skip / Use defaults
            </button>
          </div>
        )}
        <form onSubmit={handleSubmit} className="flex gap-2">
          <Input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              !sessionId
                ? 'Describe what you want to build...'
                : awaitingRequirements
                ? 'Answer Brain\'s questions above, or click Skip...'
                : isBuilding
                ? 'Ask a question or request a change...'
                : 'Chat with Brain...'
            }
            className="flex-1 text-sm"
            disabled={isStarting && !sessionId}
            autoFocus={awaitingRequirements}
          />
          <Button type="submit" size="sm" disabled={!input.trim() || (isStarting && !sessionId)}>
            <Send className="w-4 h-4" />
          </Button>
        </form>
        {isBuilding && !awaitingRequirements && (
          <p className="text-xs text-muted-foreground mt-1.5 px-1">
            Build in progress — you can still ask questions or request changes
          </p>
        )}
      </div>
    </div>
  );
}
