import { useEffect, useState } from 'react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';

interface Bottleneck {
  operation: string;
  total_time: number;
  average_time: number;
  call_count: number;
  max_time: number;
  min_time: number;
}

interface PerformanceData {
  bottlenecks: Bottleneck[];
  average_times: Record<string, number>;
}

export function PerformancePanel() {
  const [perfData, setPerfData] = useState<PerformanceData | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const fetchPerformance = async () => {
      try {
        const response = await fetch('/api/performance');
        const data = await response.json();
        setPerfData(data);
      } catch (error) {
        console.error('Failed to fetch performance data:', error);
      } finally {
        setLoading(false);
      }
    };

    fetchPerformance();
    const interval = setInterval(fetchPerformance, 5000); // Refresh every 5s
    return () => clearInterval(interval);
  }, []);

  if (loading) {
    return <div className="p-4">Loading performance data...</div>;
  }

  if (!perfData) {
    return <div className="p-4">No performance data available</div>;
  }

  const formatTime = (seconds: number): string => {
    if (seconds < 1) {
      return `${(seconds * 1000).toFixed(0)}ms`;
    }
    return `${seconds.toFixed(2)}s`;
  };

  return (
    <div className="space-y-4 p-4">
      {/* Bottlenecks */}
      <Card>
        <CardHeader>
          <CardTitle>Performance Bottlenecks</CardTitle>
          <CardDescription>Operations taking the most time</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-3">
            {perfData.bottlenecks.slice(0, 10).map((bottleneck, idx) => (
              <div key={idx} className="border-b pb-3">
                <div className="flex justify-between items-center mb-1">
                  <span className="font-mono text-sm font-semibold">{bottleneck.operation}</span>
                  <span className="text-lg font-bold text-red-600">
                    {formatTime(bottleneck.total_time)}
                  </span>
                </div>
                <div className="grid grid-cols-3 gap-2 text-xs text-gray-600">
                  <div>
                    <span className="text-gray-400">Avg:</span> {formatTime(bottleneck.average_time)}
                  </div>
                  <div>
                    <span className="text-gray-400">Calls:</span> {bottleneck.call_count}
                  </div>
                  <div>
                    <span className="text-gray-400">Max:</span> {formatTime(bottleneck.max_time)}
                  </div>
                </div>
                {/* Visual bar */}
                <div className="mt-2 bg-gray-200 rounded-full h-2">
                  <div
                    className="bg-red-500 h-2 rounded-full"
                    style={{
                      width: `${Math.min(100, (bottleneck.total_time / perfData.bottlenecks[0].total_time) * 100)}%`
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* Average Times */}
      <Card>
        <CardHeader>
          <CardTitle>Average Operation Times</CardTitle>
          <CardDescription>Mean duration per operation type</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-2">
            {Object.entries(perfData.average_times)
              .sort(([, a], [, b]) => b - a)
              .map(([operation, avgTime]) => (
                <div key={operation} className="flex justify-between items-center">
                  <span className="font-mono text-sm">{operation}</span>
                  <span className="font-bold">{formatTime(avgTime)}</span>
                </div>
              ))}
          </div>
        </CardContent>
      </Card>

      {/* Performance Summary */}
      <Card>
        <CardHeader>
          <CardTitle>Performance Summary</CardTitle>
          <CardDescription>Key metrics</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="space-y-2">
            <div className="flex justify-between">
              <span>Total Operations Tracked:</span>
              <span className="font-bold">
                {perfData.bottlenecks.reduce((sum, b) => sum + b.call_count, 0)}
              </span>
            </div>
            <div className="flex justify-between">
              <span>Total Time Spent:</span>
              <span className="font-bold">
                {formatTime(perfData.bottlenecks.reduce((sum, b) => sum + b.total_time, 0))}
              </span>
            </div>
            <div className="flex justify-between">
              <span>Slowest Operation:</span>
              <span className="font-bold text-red-600">
                {perfData.bottlenecks[0]?.operation || 'N/A'}
              </span>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
