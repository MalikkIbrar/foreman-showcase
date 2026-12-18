export type BrainState = 'IDLE' | 'PLANNING' | 'AWAITING_APPROVAL' | 'EXECUTING' | 'PAUSED' | 'CORRECTING' | 'CHANGE_REQUESTED' | 'RE_PLANNING';

export type TaskStatus = 'pending' | 'in_progress' | 'completed' | 'failed' | 'correcting';

export interface Task {
  id: string;
  title: string;
  description: string;
  status: TaskStatus;
  assigned_to: string | null;
  depends_on: string[];
  files_owned: string[];
  correction_attempts: number;
  max_corrections: number;
  result: string | null;
}

export interface WorkerEvent {
  seq: number;
  ts: number;
  type: 'brain_decision' | 'worker_action' | 'sanitization' | 'human_approval' | 'system' | 'error';
  actor: string;
  content: string;
  severity?: 'info' | 'warn' | 'error' | 'success';
}

export interface SessionState {
  id: string;
  project_id: string;
  brain_state: BrainState;
  phase: string;
  active_workers: number;
  total_tasks: number;
  completed_tasks: number;
  cost_usd: number;
}

export interface ProviderConfig {
  name: string;
  type: string;
  model: string;
  status: 'healthy' | 'degraded' | 'down';
  cost_per_1k_input: number;
  cost_per_1k_output: number;
}

export const mockSession: SessionState = {
  id: 'sess_abc123',
  project_id: 'proj_abc123',
  brain_state: 'EXECUTING',
  phase: 'implementation',
  active_workers: 3,
  total_tasks: 12,
  completed_tasks: 5,
  cost_usd: 1.47,
};

export const mockTasks: Task[] = [
  { id: 'task_001', title: 'Create User Auth API', description: 'JWT-based auth: /login /register /refresh', status: 'completed', assigned_to: 'coder_1', depends_on: [], files_owned: ['code/backend/auth/routes.py', 'code/backend/auth/models.py'], correction_attempts: 0, max_corrections: 3, result: 'PASSED_REVIEW' },
  { id: 'task_002', title: 'React Login Page', description: 'Login form with JWT token handling', status: 'completed', assigned_to: 'coder_2', depends_on: ['task_001'], files_owned: ['code/frontend/src/pages/Login.tsx'], correction_attempts: 1, max_corrections: 3, result: 'PASSED_REVIEW' },
  { id: 'task_003', title: 'Database Models', description: 'SQLAlchemy models for users, projects, tasks', status: 'completed', assigned_to: 'coder_1', depends_on: [], files_owned: ['code/backend/models/'], correction_attempts: 0, max_corrections: 3, result: 'PASSED_REVIEW' },
  { id: 'task_004', title: 'Project CRUD API', description: 'REST endpoints for project management', status: 'completed', assigned_to: 'coder_1', depends_on: ['task_003'], files_owned: ['code/backend/projects/routes.py'], correction_attempts: 0, max_corrections: 3, result: 'PASSED_REVIEW' },
  { id: 'task_005', title: 'Task CRUD API', description: 'REST endpoints for task management', status: 'completed', assigned_to: 'coder_2', depends_on: ['task_003'], files_owned: ['code/backend/tasks/routes.py'], correction_attempts: 0, max_corrections: 3, result: 'PASSED_REVIEW' },
  { id: 'task_006', title: 'WebSocket Real-time', description: 'WebSocket server for live updates', status: 'in_progress', assigned_to: 'coder_1', depends_on: ['task_004', 'task_005'], files_owned: ['code/backend/ws/handler.py'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_007', title: 'React Dashboard', description: 'Main dashboard with project list', status: 'in_progress', assigned_to: 'coder_2', depends_on: ['task_004'], files_owned: ['code/frontend/src/pages/Dashboard.tsx'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_008', title: 'React Task Board', description: 'Kanban-style task board component', status: 'in_progress', assigned_to: 'coder_3', depends_on: ['task_005'], files_owned: ['code/frontend/src/components/TaskBoard.tsx'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_009', title: 'Unit Tests - Auth', description: 'Test suite for auth endpoints', status: 'pending', assigned_to: null, depends_on: ['task_001'], files_owned: ['tests/unit/test_auth.py'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_010', title: 'Unit Tests - CRUD', description: 'Test suite for CRUD endpoints', status: 'pending', assigned_to: null, depends_on: ['task_004', 'task_005'], files_owned: ['tests/unit/test_crud.py'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_011', title: 'E2E Tests', description: 'Playwright E2E test suite', status: 'pending', assigned_to: null, depends_on: ['task_006', 'task_007', 'task_008'], files_owned: ['tests/e2e/'], correction_attempts: 0, max_corrections: 3, result: null },
  { id: 'task_012', title: 'Stripe Billing', description: 'Stripe checkout + webhook integration', status: 'pending', assigned_to: null, depends_on: ['task_001'], files_owned: ['code/backend/billing/'], correction_attempts: 0, max_corrections: 3, result: null },
];

const now = Date.now() / 1000;
export const mockEvents: WorkerEvent[] = [
  { seq: 0, ts: now - 300, type: 'system', actor: 'Brain', content: 'Session started. Loading CHECKPOINT.json...', severity: 'info' },
  { seq: 1, ts: now - 295, type: 'brain_decision', actor: 'Brain', content: 'Resuming from checkpoint. Phase: implementation. 5/12 tasks completed.', severity: 'info' },
  { seq: 2, ts: now - 280, type: 'brain_decision', actor: 'Brain', content: 'Dispatching task_006 (WebSocket) → coder_1', severity: 'info' },
  { seq: 3, ts: now - 278, type: 'brain_decision', actor: 'Brain', content: 'Dispatching task_007 (Dashboard) → coder_2', severity: 'info' },
  { seq: 4, ts: now - 275, type: 'brain_decision', actor: 'Brain', content: 'Dispatching task_008 (Task Board) → coder_3', severity: 'info' },
  { seq: 5, ts: now - 260, type: 'worker_action', actor: 'coder_1', content: 'Acquired lock: code/backend/ws/handler.py', severity: 'info' },
  { seq: 6, ts: now - 255, type: 'worker_action', actor: 'coder_2', content: 'Acquired lock: code/frontend/src/pages/Dashboard.tsx', severity: 'info' },
  { seq: 7, ts: now - 250, type: 'worker_action', actor: 'coder_3', content: 'Acquired lock: code/frontend/src/components/TaskBoard.tsx', severity: 'info' },
  { seq: 8, ts: now - 200, type: 'worker_action', actor: 'coder_1', content: 'Writing WebSocket handler with asyncio connection manager...', severity: 'info' },
  { seq: 9, ts: now - 180, type: 'worker_action', actor: 'coder_2', content: 'Generated Dashboard.tsx — fetching project list with TanStack Query', severity: 'info' },
  { seq: 10, ts: now - 160, type: 'sanitization', actor: 'Sanitizer', content: 'coder_1 output: PASSED (0 blocks, 0 warnings)', severity: 'success' },
  { seq: 11, ts: now - 155, type: 'sanitization', actor: 'Sanitizer', content: 'coder_2 output: WARNING — subprocess import detected (line 42)', severity: 'warn' },
  { seq: 12, ts: now - 140, type: 'brain_decision', actor: 'Judge', content: 'task_006 (WebSocket): Evaluating against SPEC.md...', severity: 'info' },
  { seq: 13, ts: now - 120, type: 'worker_action', actor: 'coder_3', content: 'TaskBoard: drag-and-drop with react-beautiful-dnd, responsive grid', severity: 'info' },
  { seq: 14, ts: now - 100, type: 'error', actor: 'coder_2', content: 'ModuleNotFoundError: No module named "tanstack" — installing dependency...', severity: 'error' },
  { seq: 15, ts: now - 90, type: 'worker_action', actor: 'coder_2', content: 'npm install @tanstack/react-query — SUCCESS', severity: 'success' },
  { seq: 16, ts: now - 60, type: 'brain_decision', actor: 'Judge', content: 'task_006: PASS — WebSocket handler meets spec requirements', severity: 'success' },
  { seq: 17, ts: now - 30, type: 'system', actor: 'System', content: 'CHECKPOINT saved. 6/12 tasks complete. Cost: $1.47', severity: 'info' },
];

export const mockProviders: ProviderConfig[] = [
  { name: 'claude_sonnet', type: 'anthropic', model: 'claude-sonnet-4-5', status: 'healthy', cost_per_1k_input: 0.003, cost_per_1k_output: 0.015 },
  { name: 'deepseek_v3', type: 'deepseek', model: 'deepseek-chat', status: 'healthy', cost_per_1k_input: 0.00027, cost_per_1k_output: 0.0011 },
  { name: 'gpt4o', type: 'openai', model: 'gpt-4o', status: 'degraded', cost_per_1k_input: 0.0025, cost_per_1k_output: 0.01 },
  { name: 'local_qwen', type: 'ollama', model: 'qwen2.5-coder:32b', status: 'down', cost_per_1k_input: 0, cost_per_1k_output: 0 },
];
