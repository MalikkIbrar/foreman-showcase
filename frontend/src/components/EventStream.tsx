import { useRef, useEffect, useState } from 'react';
import { Brain, Cpu, Shield, User, Server, AlertTriangle, Zap } from 'lucide-react';

const typeIcons: Record<string, React.ReactNode> = {
  brain_decision: <Brain className="w-3.5 h-3.5 text-brain" />,
  brain_state: <Brain className="w-3.5 h-3.5 text-brain" />,
  brain_thinking: <Brain className="w-3.5 h-3.5 text-brain" />,
  thought_stream: <Zap className="w-3.5 h-3.5 text-yellow-500" />,
  token_stream: <Brain className="w-3.5 h-3.5 text-primary animate-pulse" />,
  worker_action: <Cpu className="w-3.5 h-3.5 text-worker" />,
  worker_start: <Cpu className="w-3.5 h-3.5 text-worker" />,
  worker_complete: <Cpu className="w-3.5 h-3.5 text-success" />,
  worker_error: <AlertTriangle className="w-3.5 h-3.5 text-destructive" />,
  sanitization: <Shield className="w-3.5 h-3.5 text-primary" />,
  human_approval: <User className="w-3.5 h-3.5 text-success" />,
  approval_required: <User className="w-3.5 h-3.5 text-warning" />,
  system: <Server className="w-3.5 h-3.5 text-muted-foreground" />,
  error: <AlertTriangle className="w-3.5 h-3.5 text-destructive" />,
};

const severityColors: Record<string, string> = {
  info: 'text-foreground',
  warn: 'text-warning',
  error: 'text-destructive',
  success: 'text-success',
};

interface Event {
  type: string;
  seq: number;
  ts: number;
  actor?: string;
  content?: string;
  severity?: string;
  token?: string;
  worker_id?: string;
  phase?: string;
  [key: string]: any;
}

interface EventStreamProps {
  events: Event[];
}

export function EventStream({ events }: EventStreamProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  // T6-4: Accumulate streaming tokens per worker_id into live buffers
  const [tokenBuffers, setTokenBuffers] = useState<Record<string, string>>({});

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [events.length, tokenBuffers]);

  // Process token_stream events into live buffers
  useEffect(() => {
    const lastEvent = events[events.length - 1];
    if (!lastEvent) return;

    if (lastEvent.type === 'token_stream' && lastEvent.token) {
      const workerId = lastEvent.worker_id || 'brain';
      setTokenBuffers(prev => ({
        ...prev,
        [workerId]: (prev[workerId] || '') + lastEvent.token,
      }));
    } else if (lastEvent.type === 'token_stream_end') {
      // Clear buffer when stream ends
      const workerId = lastEvent.worker_id || 'brain';
      setTokenBuffers(prev => {
        const next = { ...prev };
        delete next[workerId];
        return next;
      });
    }
  }, [events.length]);

  const formatTime = (ts: number) => {
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
  };

  const formatEventContent = (event: Event) => {
    if (event.content) return event.content;

    switch (event.type) {
      case 'brain_state':
        return `State: ${event.state}`;
      case 'brain_thinking':
        return `Thinking: ${event.phase}`;
      case 'thought_stream':
        return `💭 ${event.message || ''}`;
      case 'token_stream':
        // Individual token events are collapsed into the live buffer — skip rendering
        return null;
      case 'worker_start':
        return `Started: ${event.task}`;
      case 'worker_complete':
        return `Completed task`;
      case 'approval_required':
        return `Approval required: ${event.approval_type}`;
      case 'file_written':
        return `File written: ${event.file}`;
      case 'healing_attempt':
        return `⚡ Self-healing Level ${event.level}/5 for ${event.task_id}`;
      case 'language_detected':
        return `🌐 Language detected: ${event.language}`;
      default:
        return JSON.stringify(event.data || event).slice(0, 100);
    }
  };

  // Filter out individual token events — they're shown in the live buffer
  const displayEvents = events.filter(e => e.type !== 'token_stream');

  return (
    <div className="rounded-lg border border-border bg-card overflow-hidden flex flex-col">
      <div className="px-4 py-3 border-b border-border flex items-center justify-between">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Glass-Box Stream</h3>
        <div className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full bg-success animate-pulse-glow" />
          <span className="text-[10px] text-muted-foreground font-mono">{events.length} events</span>
        </div>
      </div>

      {/* T6-4: Live token streaming buffers */}
      {Object.entries(tokenBuffers).map(([workerId, text]) => (
        <div key={workerId} className="px-3 py-2 bg-primary/5 border-b border-border">
          <div className="flex items-center gap-1.5 mb-1">
            <Brain className="w-3 h-3 text-primary animate-pulse" />
            <span className="text-[10px] text-primary font-medium uppercase tracking-wide">
              {workerId} — streaming
            </span>
          </div>
          <p className="text-xs font-mono text-foreground leading-relaxed whitespace-pre-wrap break-words">
            {text}
            <span className="inline-block w-1.5 h-3 bg-primary ml-0.5 animate-pulse" />
          </p>
        </div>
      ))}

      <div
        ref={scrollRef}
        className="flex-1 overflow-y-auto scrollbar-thin max-h-[600px] font-mono text-xs"
      >
        {displayEvents.map((event, index) => {
          const content = formatEventContent(event);
          if (content === null) return null;

          return (
            <div
              key={`${event.seq}-${index}`}
              style={{
                display: 'block',
                padding: '8px',
                borderBottom: '1px solid rgba(255, 255, 255, 0.1)',
                wordBreak: 'break-word',
                overflowWrap: 'anywhere',
              }}
              className="hover:bg-secondary/30 transition-colors"
            >
              <div style={{ display: 'block', marginBottom: '4px' }}>
                <span className="text-muted-foreground" style={{ marginRight: '8px' }}>
                  {formatTime(event.ts)}
                </span>
                <span style={{ marginRight: '8px' }}>
                  {typeIcons[event.type] || typeIcons.system}
                </span>
                <span className="text-muted-foreground">
                  {event.actor || 'system'}
                </span>
              </div>
              <div
                className={severityColors[event.severity || 'info']}
                style={{
                  display: 'block',
                  wordBreak: 'break-word',
                  overflowWrap: 'anywhere',
                  whiteSpace: 'pre-wrap',
                }}
              >
                {content}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

