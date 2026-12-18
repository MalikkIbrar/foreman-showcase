import { useState, useEffect, useRef, useCallback } from 'react';
import { Download, Zap, CheckCircle2, XCircle, Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Progress } from '@/components/ui/progress';
import { VibeChatPanel, type Message } from '@/components/VibeChatPanel';
import { VibeLiveFileTree } from '@/components/VibeLiveFileTree';
import { VibeCodeViewer } from '@/components/VibeCodeViewer';
import { Badge } from '@/components/ui/badge';

interface TaskProgress {
  done: number;
  total: number;
  inProgress: number;
  estimatedSecondsRemaining: number;
}

export default function Vibe() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessionState, setSessionState] = useState<string>('IDLE');
  const [messages, setMessages] = useState<Message[]>([]);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [recentlyWritten, setRecentlyWritten] = useState<string[]>([]);
  const [taskProgress, setTaskProgress] = useState<TaskProgress>({ done: 0, total: 0, inProgress: 0, estimatedSecondsRemaining: 0 });
  const [costUsd, setCostUsd] = useState(0);
  const [healingLevel, setHealingLevel] = useState<number | null>(null);
  const [currentWorker, setCurrentWorker] = useState<string>('');
  const [awaitingRequirements, setAwaitingRequirements] = useState(false);
  const [hasIncompleteTasks, setHasIncompleteTasks] = useState(false);
  const [streamingToken, setStreamingToken] = useState('');
  const [activeWorkers, setActiveWorkers] = useState<string[]>([]);
  const [runningAppUrl, setRunningAppUrl] = useState<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const progressPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const awaitingRef = useRef(false);

  // Keep awaitingRef in sync
  useEffect(() => { awaitingRef.current = awaitingRequirements; }, [awaitingRequirements]);

  const addMessage = useCallback((role: Message['role'], content: string) => {
    setMessages((prev) => [
      ...prev,
      { id: `${Date.now()}-${Math.random()}`, role, content, timestamp: new Date() },
    ]);
  }, []);

  // Keep ref in sync so WS handler always has current sessionId
  useEffect(() => {
    sessionIdRef.current = sessionId;
    if (sessionId) localStorage.setItem('vibe_last_session', sessionId);
  }, [sessionId]);

  // On mount: restore last session from localStorage so page refresh reconnects
  useEffect(() => {
    const saved = localStorage.getItem('vibe_last_session');
    if (saved && !sessionId) {
      // Verify session still exists before restoring
      fetch(`/api/sessions/${saved}`)
        .then(r => r.ok ? r.json() : null)
        .then(data => {
          if (data?.session_id) {
            setSessionId(data.session_id);
            sessionIdRef.current = data.session_id;
            setSessionState(data.state || 'IDLE');
            addMessage('system', `Reconnected to session ${data.session_id.slice(0, 8)}...`);
          }
        })
        .catch(() => {});
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Connect WebSocket when session is created
  useEffect(() => {
    if (!sessionId) return;

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    // Use the same host as the page (proxied via Vite in dev, direct in prod)
    const wsHost = window.location.host;
    const ws = new WebSocket(`${protocol}//${wsHost}/ws/${sessionId}`);
    wsRef.current = ws;

    ws.onmessage = (e) => {
      try {
        const event = JSON.parse(e.data);
        handleEvent(event);
      } catch {
        // ignore malformed events
      }
    };

    ws.onerror = () => addMessage('system', 'Connection error — reconnecting...');
    ws.onclose = () => {
      wsRef.current = null;
    };

    return () => {
      ws.close();
      wsRef.current = null;
    };
  }, [sessionId]);

  // Poll task progress + sync real session state from API
  useEffect(() => {
    if (!sessionId) return;
    const poll = async () => {
      try {
        const [tasksRes, costRes, sessionRes] = await Promise.all([
          fetch(`/api/sessions/${sessionId}/tasks`),
          fetch(`/api/costs/session/${sessionId}`),
          fetch(`/api/sessions/${sessionId}`),
        ]);
        if (tasksRes.ok) {
          const data = await tasksRes.json();
          const tasks = data.tasks ?? [];
          const done = tasks.filter((t: any) => ['completed', 'skipped'].includes(t.status)).length;
          const inProg = tasks.filter((t: any) => t.status === 'in_progress').length;
          const incomplete = tasks.filter((t: any) => ['failed', 'pending', 'in_progress'].includes(t.status)).length;
          setTaskProgress((prev) => ({ ...prev, done, total: tasks.length, inProgress: inProg }));
          setHasIncompleteTasks(incomplete > 0 && tasks.length > 0);
        }
        if (costRes.ok) {
          const data = await costRes.json();
          setCostUsd(data.total_cost_usd ?? 0);
        }
        // Sync real state from API — this catches FAILED/EXECUTING after page refresh
        if (sessionRes.ok) {
          const data = await sessionRes.json();
          if (data.state && data.state !== 'IDLE') {
            setSessionState(data.state);
          }
        }
      } catch {
        // ignore
      }
    };
    poll();
    progressPollRef.current = setInterval(poll, 5000);
    return () => {
      if (progressPollRef.current) clearInterval(progressPollRef.current);
    };
  }, [sessionId]);

  const handleEvent = useCallback((event: any) => {
    switch (event.type) {
      case 'brain_state':
        setSessionState(event.state);
        if (event.state === 'COMPLETED') {
          addMessage('system', '✅ Project completed successfully!');
          setHealingLevel(null);
        } else if (event.state === 'FAILED') {
          // Don't show generic message here — brain_error will show the actual reason
          setHealingLevel(null);
        }
        break;
      case 'brain_error':
        // Show the actual error message clearly, like Cursor/Kiro does
        setMessages((prev) => [
          ...prev,
          {
            id: `${Date.now()}-${Math.random()}`,
            role: 'thought' as const,
            content: `❌ Build failed: ${event.error || 'Unknown error'}`,
            timestamp: new Date(),
            worker: 'brain',
          },
        ]);
        addMessage('system', '💡 Click ▶ Resume in the bottom bar to retry, or + New to start fresh.');
        break;
      case 'thought_stream':
        setMessages((prev) => [
          ...prev,
          {
            id: `${Date.now()}-${Math.random()}`,
            role: 'thought' as const,
            content: event.message,
            timestamp: new Date(),
            worker: event.worker,
          },
        ]);
        break;
      case 'terminal_stream':
        setMessages((prev) => [
          ...prev,
          {
            id: `${Date.now()}-${Math.random()}`,
            role: 'terminal' as const,
            content: event.output ?? '',
            timestamp: new Date(),
            command: event.command,
            exitCode: event.exit_code,
          },
        ]);
        break;
      case 'brain_question':
        addMessage('brain', event.questions);
        setAwaitingRequirements(true);
        break;
      case 'requirements_ready':
        setAwaitingRequirements(false);
        addMessage('system', '✅ Requirements captured. Starting architecture design...');
        break;
      case 'plan_ready':
        addMessage('brain', `Plan ready: ${event.tasks_count} tasks. Starting build...`);
        // Auto-approve plan in vibe mode
        if (sessionId) {
          fetch(`/api/sessions/${sessionId}/approve_plan`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ approved: true }),
          }).catch(() => {});
        }
        break;
      case 'task_dispatched':
        setCurrentWorker(`Writing ${event.title}...`);
        break;
      case 'task_completed':
        setCurrentWorker('');
        if (event.files_written?.length) {
          setRecentlyWritten(event.files_written);
          setTimeout(() => setRecentlyWritten([]), 3000);
        }
        break;
      case 'healing_attempt':
        setHealingLevel(event.level);
        break;
      case 'healing_loop_detected':
        addMessage('thought', `Loop detected — escalating to Level ${event.escalating_to}`);
        break;
      case 'language_detected':
        addMessage('system', `Detected language: ${event.language}`);
        break;
      case 'brain_complete':
        setHealingLevel(null);
        setCurrentWorker('');
        setActiveWorkers([]);
        setStreamingToken('');
        break;
      case 'brain_chat':
        // Brain replied via WebSocket — skip to avoid duplicates (handleSendMessage already adds it)
        break;
      case 'token_stream':
        // Live LLM token stream — accumulate into a streaming indicator
        setStreamingToken((prev) => {
          const next = prev + (event.token ?? '');
          return next.length > 400 ? '...' + next.slice(-380) : next;
        });
        break;
      case 'worker_start':
        setActiveWorkers((prev) => [...new Set([...prev, event.worker_id])]);
        setStreamingToken('');
        break;
      case 'worker_complete':
      case 'worker_error':
      case 'worker_cancelled':
        setActiveWorkers((prev) => prev.filter((w) => w !== event.worker_id));
        setStreamingToken('');
        break;
      case 'worker_thinking':
        if (event.worker_id) setCurrentWorker(`${event.worker_id} thinking...`);
        break;
    }
  }, [sessionId, addMessage]);

  const handleNewProject = async (description: string) => {
    addMessage('user', description);
    try {
      const res = await fetch('/api/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description }),
      });
      if (!res.ok) throw new Error('Failed to create session');
      const data = await res.json();
      setSessionId(data.session_id);
      addMessage('system', 'Session started. Brain is gathering requirements...');
    } catch (err) {
      addMessage('system', `Error: ${err}`);
    }
  };

  const handleSendMessage = async (message: string) => {
    addMessage('user', message);
    const sid = sessionIdRef.current;
    if (!sid) return;

    // If Brain is waiting for requirements answers, submit as requirements_answer
    if (awaitingRef.current) {
      setAwaitingRequirements(false);
      awaitingRef.current = false;
      try {
        await fetch(`/api/sessions/${sid}/requirements_answer`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ answer: message }),
        });
      } catch {
        addMessage('system', 'Could not submit requirements answer.');
      }
      return;
    }

    try {
      const res = await fetch(`/api/sessions/${sid}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message }),
      });
      if (res.ok) {
        const data = await res.json();
        // Response comes back directly from API — show it immediately
        // (also arrives via brain_chat WebSocket event, deduplicate by not adding twice)
        if (data.response) {
          addMessage('brain', data.response);
        }
      } else {
        const err = await res.json().catch(() => ({ detail: 'Unknown error' }));
        addMessage('system', `Brain couldn't respond: ${err.detail}`);
      }
    } catch {
      addMessage('system', 'Could not reach Brain — check that the backend is running.');
    }
  };

  const handleSkipRequirements = async () => {
    const sid = sessionIdRef.current;
    if (!sid) return;
    setAwaitingRequirements(false);
    awaitingRef.current = false;
    addMessage('system', 'Skipping — using sensible defaults...');
    try {
      await fetch(`/api/sessions/${sid}/requirements_answer`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answer: 'Use sensible defaults. Keep it simple and working.' }),
      });
    } catch {
      addMessage('system', 'Could not submit requirements answer.');
    }
  };

  const handleResume = async () => {
    const sid = sessionIdRef.current;
    if (!sid) return;
    addMessage('system', '▶️ Resuming — re-dispatching incomplete tasks...');
    try {
      const res = await fetch(`/api/sessions/${sid}/resume`, { method: 'POST' });
      if (!res.ok) {
        const err = await res.json();
        addMessage('system', `Resume failed: ${err.detail}`);
      }
    } catch {
      addMessage('system', 'Could not reach backend to resume.');
    }
  };

  const handleNewSession = () => {
    localStorage.removeItem('vibe_last_session');
    // Reset all state to start a fresh project
    setSessionId(null);
    sessionIdRef.current = null;
    setSessionState('IDLE');
    setMessages([]);
    setTaskProgress({ done: 0, total: 0, inProgress: 0, estimatedSecondsRemaining: 0 });
    setCostUsd(0);
    setHealingLevel(null);
    setCurrentWorker('');
    setHasIncompleteTasks(false);
    setRunningAppUrl(null);
    setAwaitingRequirements(false);
    awaitingRef.current = false;
    if (wsRef.current) { wsRef.current.close(); wsRef.current = null; }
    if (progressPollRef.current) { clearInterval(progressPollRef.current); }
  };

  const handleRunApp = async () => {
    const sid = sessionIdRef.current;
    if (!sid) return;
    addMessage('system', '🚀 Starting your app...');
    try {
      const res = await fetch(`/api/sessions/${sid}/run`, { method: 'POST' });
      if (res.ok) {
        const data = await res.json();
        setRunningAppUrl(data.url);
        addMessage('brain', `✅ App is running at **${data.url}**\n\nClick the link to open it in your browser.`);
      } else {
        const err = await res.json().catch(() => ({ detail: 'Unknown error' }));
        addMessage('system', `❌ Could not start app: ${err.detail}`);
      }
    } catch {
      addMessage('system', '❌ Could not reach backend to start app.');
    }
  };

  const handleDownloadZip = () => {
    if (!sessionId) return;
    window.open(`/api/sessions/${sessionId}/download-zip`, '_blank');
  };

  const progressPct = taskProgress.total > 0
    ? Math.round((taskProgress.done / taskProgress.total) * 100)
    : 0;

  const formatTime = (secs: number) => {
    if (secs <= 0) return '';
    if (secs < 60) return `~${secs}s`;
    return `~${Math.ceil(secs / 60)}m`;
  };

  const isBuilding = ['EXECUTING', 'ARCHITECTING', 'ARCHITECTURE_REVIEW', 'REQUIREMENTS_CHAT'].includes(sessionState);
  const isComplete = sessionState === 'COMPLETED';

  return (
    <div className="flex flex-col h-screen bg-background overflow-hidden">
      {/* Three-panel layout */}
      <div className="flex flex-1 overflow-hidden">
        {/* Left: Chat */}
        <div className="w-80 shrink-0 flex flex-col border-r border-border overflow-hidden">
          <VibeChatPanel
            sessionId={sessionId}
            sessionState={sessionState}
            costUsd={costUsd}
            onSendMessage={handleSendMessage}
            onNewProject={handleNewProject}
            onSkipRequirements={handleSkipRequirements}
            messages={messages}
            awaitingRequirements={awaitingRequirements}
            streamingToken={streamingToken}
            activeWorkers={activeWorkers}
          />
        </div>

        {/* Center: File Tree */}
        <div className="w-56 shrink-0 flex flex-col border-r border-border overflow-hidden">
          <VibeLiveFileTree
            sessionId={sessionId}
            onFileSelect={setSelectedFile}
            selectedFile={selectedFile}
            recentlyWritten={recentlyWritten}
          />
        </div>

        {/* Right: Code Viewer */}
        <div className="flex-1 flex flex-col overflow-hidden">
          <VibeCodeViewer sessionId={sessionId} filePath={selectedFile} />
        </div>
      </div>

      {/* Bottom bar */}
      <div className="h-10 border-t border-border bg-muted/30 flex items-center px-4 gap-4 shrink-0">
        {/* Task progress */}
        {taskProgress.total > 0 && (
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-xs text-muted-foreground shrink-0">
              {taskProgress.done}/{taskProgress.total} tasks
            </span>
            <Progress value={progressPct} className="w-24 h-1.5" />
            {taskProgress.estimatedSecondsRemaining > 0 && isBuilding && (
              <span className="text-xs text-muted-foreground shrink-0">
                {formatTime(taskProgress.estimatedSecondsRemaining)} remaining
              </span>
            )}
          </div>
        )}

        {/* Current worker */}
        {currentWorker && (
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground min-w-0">
            <Loader2 className="w-3 h-3 animate-spin shrink-0" />
            <span className="truncate">{currentWorker}</span>
          </div>
        )}

        {/* Healing indicator */}
        {healingLevel !== null && (
          <Badge variant="outline" className="text-xs gap-1 border-yellow-500/50 text-yellow-600 dark:text-yellow-400">
            <Zap className="w-3 h-3" />
            Self-healing L{healingLevel}/5
          </Badge>
        )}

        {/* Status icon + action buttons */}
        <div className="ml-auto flex items-center gap-2">
          {isBuilding && <Loader2 className="w-3.5 h-3.5 animate-spin text-primary" />}
          {isComplete && <CheckCircle2 className="w-3.5 h-3.5 text-green-500" />}
          {sessionState === 'FAILED' && <XCircle className="w-3.5 h-3.5 text-destructive" />}

          {/* Run App button — shown when COMPLETED */}
          {sessionId && isComplete && (
            <Button
              variant="default"
              size="sm"
              className="h-6 text-xs px-2 gap-1 bg-green-700 hover:bg-green-600 text-white"
              onClick={handleRunApp}
            >
              ▶ Run App
            </Button>
          )}

          {/* Live app URL — clickable link */}
          {runningAppUrl && (
            <a
              href={runningAppUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-green-400 hover:text-green-300 underline font-mono shrink-0"
            >
              🌐 {runningAppUrl}
            </a>
          )}

          {/* Resume button — shown when session has incomplete tasks and isn't actively building */}
          {sessionId && hasIncompleteTasks && !isBuilding && (
            <Button
              variant="default"
              size="sm"
              className="h-6 text-xs px-2 gap-1 bg-amber-600 hover:bg-amber-500 text-white"
              onClick={handleResume}
            >
              ▶ Resume
            </Button>
          )}

          {/* New Project button */}
          <Button
            variant="outline"
            size="sm"
            className="h-6 text-xs px-2 gap-1"
            onClick={handleNewSession}
          >
            + New
          </Button>

          {/* Download ZIP */}
          {sessionId && (
            <Button
              variant="outline"
              size="sm"
              className="h-6 text-xs px-2 gap-1"
              onClick={handleDownloadZip}
              disabled={!isComplete && taskProgress.done === 0}
            >
              <Download className="w-3 h-3" />
              ZIP
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
