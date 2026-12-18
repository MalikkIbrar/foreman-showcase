import { useState, useEffect } from 'react';

export interface Task {
  id: string;
  title: string;
  description: string;
  depends_on: string[];
  files_owned: string[];
  status: string;
  max_corrections?: number;
  correction_attempts?: number;
}

export function useTasks(sessionId: string | null) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!sessionId) return;

    const fetchTasks = async () => {
      setLoading(true);
      try {
        const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/tasks`);
        
        if (!response.ok) {
          throw new Error('Failed to fetch tasks');
        }
        
        const data = await response.json();
        setTasks(data.tasks || []);
        setError(null);
      } catch (err) {
        console.error('Failed to fetch tasks:', err);
        setError('Failed to fetch tasks');
      } finally {
        setLoading(false);
      }
    };

    fetchTasks();
    
    // Poll for updates every 2 seconds
    const interval = setInterval(fetchTasks, 2000);
    
    return () => clearInterval(interval);
  }, [sessionId]);

  return { tasks, loading, error };
}
