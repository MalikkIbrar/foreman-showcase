import { useState, useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Sidebar } from '@/components/Sidebar';
import { BrainStatus } from '@/components/BrainStatus';
import { TaskList } from '@/components/TaskList';
import { EventStream } from '@/components/EventStream';
import { SessionControls } from '@/components/SessionControls';
import { ProviderPanel } from '@/components/ProviderPanel';
import { FileExplorer } from '@/components/FileExplorer';
import { RunOutput } from '@/components/RunOutput';
import { ChatPanel } from '@/components/ChatPanel';
import { ResearchPanel } from '@/components/ResearchPanel';
import { SkillsPanel } from '@/components/SkillsPanel';
import { ContextPanel } from '@/components/ContextPanel';
import { CostPanel } from '@/components/CostPanel';
import { PerformancePanel } from '@/components/PerformancePanel';
import { useSession } from '@/hooks/useSession';
import { useTasks } from '@/hooks/useTasks';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Loader2, CheckCircle, XCircle } from 'lucide-react';

const REQUIREMENTS_CHAT_STATES = ['REQUIREMENTS_CHAT'];
const ARCHITECTING_STATES = ['REQUIREMENTS_READY', 'ARCHITECTING', 'ARCHITECTURE_REVIEW'];
const PLAN_READY_STATES = ['PLAN_READY'];

const Index = () => {
  const [searchParams] = useSearchParams();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [projectDescription, setProjectDescription] = useState('');
  const [creating, setCreating] = useState(false);
  const [showStartDialog, setShowStartDialog] = useState(false);
  const [costUsd, setCostUsd] = useState(0);

  // Requirements chat state
  const [brainQuestions, setBrainQuestions] = useState<string | null>(null);
  const [requirementsAnswer, setRequirementsAnswer] = useState('');
  const [sendingAnswer, setSendingAnswer] = useState(false);

  // Plan approval state
  const [approvingPlan, setApprovingPlan] = useState(false);

  // Check for session query parameter on mount
  useEffect(() => {
    const sessionParam = searchParams.get('session');
    if (sessionParam) {
      setSessionId(sessionParam);
    }
  }, [searchParams]);

  const { session, events, connected, sendApproval, sendChange, requestPause, requestResume } = useSession(sessionId);
  const { tasks } = useTasks(sessionId);

  // Listen for brain_question events
  useEffect(() => {
    const qEvent = [...events].reverse().find(e => e.type === 'brain_question');
    if (qEvent) {
      const data = qEvent.data || qEvent;
      if (data.questions) setBrainQuestions(data.questions);
    }
  }, [events]);

  // Fetch cost data for current session
  useEffect(() => {
    if (!sessionId) return;
    const fetchCost = async () => {
      try {
        const response = await fetch(`http://localhost:8000/api/costs/session/${sessionId}`);
        if (response.ok) {
          const data = await response.json();
          setCostUsd(data.total_cost_usd || 0);
        }
      } catch (err) {
        console.error('Failed to fetch cost:', err);
      }
    };
    fetchCost();
    const interval = setInterval(fetchCost, 3000);
    return () => clearInterval(interval);
  }, [sessionId]);

  const handleCreateSession = async () => {
    if (!projectDescription.trim()) return;
    setCreating(true);
    try {
      const response = await fetch('http://localhost:8000/api/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description: projectDescription })
      });
      if (response.ok) {
        const data = await response.json();
        setSessionId(data.session_id);
        setShowStartDialog(false);
        setProjectDescription('');
      }
    } catch (err) {
      console.error('Failed to create session:', err);
    } finally {
      setCreating(false);
    }
  };

  const handleSendRequirementsAnswer = async () => {
    if (!sessionId || !requirementsAnswer.trim()) return;
    setSendingAnswer(true);
    try {
      await fetch(`http://localhost:8000/api/sessions/${sessionId}/requirements_answer`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answer: requirementsAnswer })
      });
      setRequirementsAnswer('');
      setBrainQuestions(null);
    } catch (err) {
      console.error('Failed to send answer:', err);
    } finally {
      setSendingAnswer(false);
    }
  };

  const handleApprovePlan = async (approved: boolean) => {
    if (!sessionId) return;
    setApprovingPlan(true);
    try {
      await fetch(`http://localhost:8000/api/sessions/${sessionId}/approve_plan`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approved })
      });
    } catch (err) {
      console.error('Failed to approve plan:', err);
    } finally {
      setApprovingPlan(false);
    }
  };

  const activeWorkers = events.filter(e => e.type === 'worker_start').length -
                        events.filter(e => e.type === 'worker_complete').length;

  const isExecuting = session?.state === 'EXECUTING' || session?.state === 'PLANNING';
  const state = session?.state || 'IDLE';
  const isRequirementsChat = REQUIREMENTS_CHAT_STATES.includes(state);
  const isArchitecting = ARCHITECTING_STATES.includes(state);
  const isPlanReady = PLAN_READY_STATES.includes(state);

  return (
    <div className="flex h-screen bg-background overflow-hidden">
      <Sidebar />
      <div className="flex-1 flex flex-col min-w-0">
        <header className="h-14 border-b border-border flex items-center justify-between px-6 shrink-0">
          <div>
            <h1 className="text-sm font-semibold text-foreground">FOREMAN — AI Software Factory</h1>
            <p className="text-[10px] text-muted-foreground font-mono">
              {sessionId ? `session: ${sessionId.slice(0, 8)}` : 'no active session'}
              {connected && <span className="ml-2 text-success">● connected</span>}
            </p>
          </div>
          <div className="flex items-center gap-3">
            {!sessionId && (
              <Button size="sm" onClick={() => setShowStartDialog(true)}>
                Start New Project
              </Button>
            )}
            {sessionId && (
              <span className="text-[10px] font-mono px-2 py-1 rounded bg-primary/10 text-primary">
                {activeWorkers} workers active
              </span>
            )}
          </div>
        </header>
        <main className="flex-1 overflow-y-auto p-6 scrollbar-thin">
          {!sessionId ? (
            <div className="flex items-center justify-center h-full">
              <div className="text-center space-y-4">
                <h2 className="text-2xl font-bold">Welcome to FOREMAN</h2>
                <p className="text-muted-foreground">Start a new project to begin</p>
                <Button onClick={() => setShowStartDialog(true)}>
                  Start New Project
                </Button>
              </div>
            </div>
          ) : isRequirementsChat ? (
            /* ── Phase 0: Requirements Chat ── */
            <div className="flex items-center justify-center h-full">
              <div className="w-full max-w-2xl space-y-6">
                <div className="text-center space-y-2">
                  <h2 className="text-xl font-semibold">Brain is clarifying requirements</h2>
                  <p className="text-sm text-muted-foreground">Answer the questions below so Brain can design your project precisely.</p>
                </div>
                {brainQuestions && (
                  <div className="rounded-lg border border-border bg-card p-4 text-sm whitespace-pre-wrap">
                    {brainQuestions}
                  </div>
                )}
                {!brainQuestions && (
                  <div className="flex items-center justify-center gap-2 text-muted-foreground text-sm">
                    <Loader2 className="w-4 h-4 animate-spin" />
                    Brain is generating questions...
                  </div>
                )}
                <Textarea
                  placeholder="Type your answers here..."
                  value={requirementsAnswer}
                  onChange={(e) => setRequirementsAnswer(e.target.value)}
                  rows={6}
                  disabled={!brainQuestions}
                />
                <Button
                  className="w-full"
                  onClick={handleSendRequirementsAnswer}
                  disabled={!requirementsAnswer.trim() || sendingAnswer || !brainQuestions}
                >
                  {sendingAnswer && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
                  Send Answers
                </Button>
              </div>
            </div>
          ) : isArchitecting ? (
            /* ── Phase 1-2: Architecting ── */
            <div className="flex items-center justify-center h-full">
              <div className="text-center space-y-4">
                <Loader2 className="w-10 h-10 animate-spin mx-auto text-primary" />
                <h2 className="text-xl font-semibold">Brain is designing your project...</h2>
                <p className="text-sm text-muted-foreground">
                  {state === 'ARCHITECTURE_REVIEW' ? 'Reviewing and refining the architecture...' : 'Generating REQUIREMENTS.md, SPEC.md, DESIGN.md, and TASKS.json'}
                </p>
                <EventStream events={events} />
              </div>
            </div>
          ) : isPlanReady ? (
            /* ── Phase 3: Plan Approval ── */
            <div className="flex items-center justify-center h-full">
              <div className="w-full max-w-2xl space-y-6">
                <div className="text-center space-y-2">
                  <h2 className="text-xl font-semibold">Your project plan is ready</h2>
                  <p className="text-sm text-muted-foreground">
                    Brain has generated REQUIREMENTS.md, SPEC.md, DESIGN.md, and TASKS.json.
                    Review and approve to start execution.
                  </p>
                </div>
                <div className="rounded-lg border border-border bg-card p-4 space-y-3">
                  <div className="text-sm font-medium">Plan summary</div>
                  <div className="text-xs text-muted-foreground space-y-1">
                    <div>• {tasks.length} tasks generated</div>
                    <div>• REQUIREMENTS.md, SPEC.md, DESIGN.md written</div>
                    <div>• All tasks have acceptance criteria and constraints</div>
                  </div>
                </div>
                <div className="flex gap-3">
                  <Button
                    className="flex-1"
                    onClick={() => handleApprovePlan(true)}
                    disabled={approvingPlan}
                  >
                    {approvingPlan ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <CheckCircle className="w-4 h-4 mr-2" />}
                    Approve Plan
                  </Button>
                  <Button
                    variant="outline"
                    className="flex-1"
                    onClick={() => handleApprovePlan(false)}
                    disabled={approvingPlan}
                  >
                    <XCircle className="w-4 h-4 mr-2" />
                    Reject
                  </Button>
                </div>
              </div>
            </div>
          ) : (
            /* ── Execution view (unchanged) ── */
            <div className="grid grid-cols-1 xl:grid-cols-4 gap-6 max-w-[1800px]">
              {/* Left column */}
              <div className="space-y-6">
                <BrainStatus
                  state={state}
                  tasks={tasks}
                  activeWorkers={activeWorkers}
                  costUsd={costUsd}
                />
                <SessionControls
                  state={state}
                  sessionId={sessionId}
                  activeWorkers={activeWorkers}
                  costUsd={costUsd}
                  onPause={requestPause}
                  onResume={requestResume}
                  onApprove={() => sendApproval(true)}
                  onRequestChange={sendChange}
                />
                <ProviderPanel providers={[]} />
              </div>

              {/* Center column */}
              <div className="xl:col-span-2 space-y-6">
                <Tabs defaultValue="tasks" className="w-full">
                  <TabsList className="grid w-full grid-cols-7">
                    <TabsTrigger value="tasks">Tasks</TabsTrigger>
                    <TabsTrigger value="files">Files</TabsTrigger>
                    <TabsTrigger value="research">Research</TabsTrigger>
                    <TabsTrigger value="skills">Skills</TabsTrigger>
                    <TabsTrigger value="context">Context</TabsTrigger>
                    <TabsTrigger value="cost">Cost</TabsTrigger>
                    <TabsTrigger value="performance">Performance</TabsTrigger>
                  </TabsList>
                  <TabsContent value="tasks" className="mt-4">
                    <TaskList tasks={tasks} />
                  </TabsContent>
                  <TabsContent value="files" className="mt-4">
                    <FileExplorer sessionId={sessionId} isExecuting={isExecuting} />
                  </TabsContent>
                  <TabsContent value="research" className="mt-4">
                    <ResearchPanel sessionId={sessionId} />
                  </TabsContent>
                  <TabsContent value="skills" className="mt-4">
                    <SkillsPanel />
                  </TabsContent>
                  <TabsContent value="context" className="mt-4">
                    <ContextPanel sessionId={sessionId} />
                  </TabsContent>
                  <TabsContent value="cost" className="mt-4">
                    <CostPanel />
                  </TabsContent>
                  <TabsContent value="performance" className="mt-4">
                    <PerformancePanel />
                  </TabsContent>
                </Tabs>

                {(session?.state === 'COMPLETED' || session?.state === 'FAILED') && (
                  <RunOutput events={events} brainState={state} />
                )}
              </div>

              {/* Right column — Chat + Glass Box Event Stream side by side */}
              <div className="xl:col-span-1 space-y-6">
                <div className="flex gap-3 h-[520px]">
                  {/* Brain Chat — 60% */}
                  <div className="flex-[3] min-w-0">
                    <ChatPanel sessionId={sessionId} events={events} />
                  </div>
                  {/* Glass Box Event Stream — 40% */}
                  <div className="flex-[2] min-w-0 rounded-lg border border-border bg-black/40 backdrop-blur-sm flex flex-col overflow-hidden">
                    <div className="px-3 py-2 border-b border-border text-[10px] font-mono text-muted-foreground shrink-0">
                      ● LIVE EVENTS
                    </div>
                    <div className="flex-1 overflow-y-auto p-2 space-y-1 scrollbar-thin">
                      {events.slice(-100).map((ev, i) => (
                        <div key={i} className="text-[10px] font-mono text-green-400/80 leading-relaxed break-all">
                          <span className="text-muted-foreground mr-1">{ev.type}</span>
                          {ev.message || ev.data?.message || ev.status || ''}
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </main>
      </div>

      <Dialog open={showStartDialog} onOpenChange={setShowStartDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Start New Project</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <Textarea
              placeholder="Describe what you want to build..."
              value={projectDescription}
              onChange={(e) => setProjectDescription(e.target.value)}
              rows={6}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowStartDialog(false)}>
              Cancel
            </Button>
            <Button
              onClick={handleCreateSession}
              disabled={!projectDescription.trim() || creating}
            >
              {creating && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              Start Project
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default Index;
