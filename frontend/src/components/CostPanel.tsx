import { useEffect, useState } from 'react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';

interface CostCall {
  timestamp: number;
  worker_id: string;
  task_id: string;
  model_name: string;
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  estimated_cost_usd: number;
  operation: string;
}

interface CostData {
  total_cost_usd: number;
  breakdown: {
    by_model: Record<string, number>;
    by_operation: Record<string, number>;
    total: number;
  };
  recent_calls: CostCall[];
}

export function CostPanel() {
  const [costData, setCostData] = useState<CostData | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const fetchCosts = async () => {
      try {
        const response = await fetch('/api/costs');
        const data = await response.json();
        setCostData(data);
      } catch (error) {
        console.error('Failed to fetch cost data:', error);
      } finally {
        setLoading(false);
      }
    };

    fetchCosts();
    const interval = setInterval(fetchCosts, 5000); // Refresh every 5s
    return () => clearInterval(interval);
  }, []);

  if (loading) {
    return <div className="p-4">Loading cost data...</div>;
  }

  if (!costData) {
    return <div className="p-4">No cost data available</div>;
  }

  return (
    <div className="space-y-4 p-4">
      {/* Total Cost */}
      <Card>
        <CardHeader>
          <CardTitle>Total Cost</CardTitle>
          <CardDescription>All-time LLM API costs</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="text-4xl font-bold text-green-600">
            ${costData.total_cost_usd.toFixed(4)}
          </div>
        </CardContent>
      </Card>

      {/* Cost by Model */}
      <Card>
        <CardHeader>
          <CardTitle>Cost by Model</CardTitle>
          <CardDescription>Breakdown by LLM provider</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-2">
            {Object.entries(costData.breakdown.by_model).map(([model, cost]) => (
              <div key={model} className="flex justify-between items-center">
                <span className="font-mono text-sm">{model}</span>
                <span className="font-bold">${cost.toFixed(4)}</span>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* Cost by Operation */}
      <Card>
        <CardHeader>
          <CardTitle>Cost by Operation</CardTitle>
          <CardDescription>Breakdown by operation type</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-2">
            {Object.entries(costData.breakdown.by_operation)
              .sort(([, a], [, b]) => b - a)
              .slice(0, 10)
              .map(([operation, cost]) => (
                <div key={operation} className="flex justify-between items-center">
                  <span className="font-mono text-sm">{operation}</span>
                  <span className="font-bold">${cost.toFixed(4)}</span>
                </div>
              ))}
          </div>
        </CardContent>
      </Card>

      {/* Recent Calls */}
      <Card>
        <CardHeader>
          <CardTitle>Recent LLM Calls</CardTitle>
          <CardDescription>Last 20 API calls</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-2 max-h-96 overflow-y-auto">
            {costData.recent_calls.map((call, idx) => (
              <div key={idx} className="border-b pb-2 text-sm">
                <div className="flex justify-between">
                  <span className="font-mono">{call.operation}</span>
                  <span className="font-bold">${call.estimated_cost_usd.toFixed(6)}</span>
                </div>
                <div className="text-xs text-gray-500">
                  {call.model_name} • {call.estimated_input_tokens} in / {call.estimated_output_tokens} out
                </div>
                <div className="text-xs text-gray-400">
                  {new Date(call.timestamp * 1000).toLocaleTimeString()}
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
