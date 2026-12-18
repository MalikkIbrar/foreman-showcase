import React, { useState, useEffect } from 'react';

interface ContextStats {
  total_events: number;
  compressed_events: number;
  summaries_count: number;
  disk_size: number;
}

interface ContextPanelProps {
  sessionId: string;
}

export const ContextPanel: React.FC<ContextPanelProps> = ({ sessionId }) => {
  const [stats, setStats] = useState<ContextStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    loadStats();
    const interval = setInterval(loadStats, 5000); // Refresh every 5s
    return () => clearInterval(interval);
  }, [sessionId]);

  const loadStats = async () => {
    try {
      const response = await fetch(`/api/sessions/${sessionId}/context`);
      const data = await response.json();
      setStats(data);
      setLoading(false);
    } catch (err) {
      console.error('Failed to load context stats:', err);
      setLoading(false);
    }
  };

  const exportContext = async () => {
    setExporting(true);
    try {
      const response = await fetch(`/api/sessions/${sessionId}/context`);
      const data = await response.json();
      
      // Create downloadable JSON file
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `context-${sessionId}-${Date.now()}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch (err) {
      console.error('Failed to export context:', err);
      alert('Failed to export context');
    } finally {
      setExporting(false);
    }
  };

  const formatBytes = (bytes: number): string => {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
  };

  if (loading) {
    return <div className="context-panel"><p>Loading context stats...</p></div>;
  }

  if (!stats) {
    return <div className="context-panel"><p>No context data available</p></div>;
  }

  const compressionRatio = stats.total_events > 0 
    ? ((stats.compressed_events / (stats.total_events + stats.compressed_events)) * 100).toFixed(1)
    : '0';

  return (
    <div className="context-panel">
      <h2>Context Manager</h2>

      {/* Stats Cards */}
      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-label">Full Events</div>
          <div className="stat-value">{stats.total_events}</div>
          <div className="stat-description">Recent events in full detail</div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Compressed Events</div>
          <div className="stat-value">{stats.compressed_events}</div>
          <div className="stat-description">Older events summarized</div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Summaries</div>
          <div className="stat-value">{stats.summaries_count}</div>
          <div className="stat-description">Compression batches</div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Disk Size</div>
          <div className="stat-value">{formatBytes(stats.disk_size)}</div>
          <div className="stat-description">Context file size</div>
        </div>
      </div>

      {/* Compression Info */}
      <div className="compression-info">
        <h3>Compression Statistics</h3>
        <div className="compression-bar-container">
          <div className="compression-bar">
            <div 
              className="compression-bar-fill"
              style={{ width: `${compressionRatio}%` }}
            />
          </div>
          <div className="compression-label">
            {compressionRatio}% of events compressed
          </div>
        </div>
        <div className="compression-details">
          <p>
            <strong>Total Events:</strong> {stats.total_events + stats.compressed_events}
          </p>
          <p>
            <strong>Memory Efficiency:</strong> Keeping last {stats.total_events} events in full, 
            {stats.compressed_events} older events compressed into {stats.summaries_count} summaries
          </p>
        </div>
      </div>

      {/* Timeline */}
      <div className="timeline-section">
        <h3>Context Timeline</h3>
        <div className="timeline">
          {stats.summaries_count > 0 && (
            <div className="timeline-item summary">
              <div className="timeline-marker"></div>
              <div className="timeline-content">
                <strong>{stats.summaries_count} Summaries</strong>
                <p>{stats.compressed_events} compressed events</p>
              </div>
            </div>
          )}
          <div className="timeline-item current">
            <div className="timeline-marker"></div>
            <div className="timeline-content">
              <strong>Current Window</strong>
              <p>{stats.total_events} full events</p>
            </div>
          </div>
        </div>
      </div>

      {/* Export Button */}
      <div className="export-section">
        <button 
          onClick={exportContext}
          disabled={exporting}
          className="export-button"
        >
          {exporting ? 'Exporting...' : 'Export Context as JSON'}
        </button>
        <p className="export-description">
          Download full context including events and summaries for debugging
        </p>
      </div>

      <style jsx>{`
        .context-panel {
          padding: 20px;
        }
        .stats-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
          gap: 20px;
          margin-bottom: 30px;
        }
        .stat-card {
          background: white;
          padding: 20px;
          border-radius: 8px;
          border: 1px solid #dee2e6;
        }
        .stat-label {
          font-size: 12px;
          color: #6c757d;
          text-transform: uppercase;
          font-weight: 600;
          margin-bottom: 8px;
        }
        .stat-value {
          font-size: 32px;
          font-weight: 700;
          color: #212529;
          margin-bottom: 8px;
        }
        .stat-description {
          font-size: 13px;
          color: #6c757d;
        }
        .compression-info {
          background: white;
          padding: 20px;
          border-radius: 8px;
          border: 1px solid #dee2e6;
          margin-bottom: 30px;
        }
        .compression-bar-container {
          margin: 20px 0;
        }
        .compression-bar {
          height: 30px;
          background: #e9ecef;
          border-radius: 15px;
          overflow: hidden;
          margin-bottom: 10px;
        }
        .compression-bar-fill {
          height: 100%;
          background: linear-gradient(90deg, #28a745, #20c997);
          transition: width 0.3s ease;
        }
        .compression-label {
          text-align: center;
          font-size: 14px;
          color: #495057;
          font-weight: 500;
        }
        .compression-details {
          margin-top: 15px;
          padding-top: 15px;
          border-top: 1px solid #dee2e6;
        }
        .compression-details p {
          margin: 8px 0;
          font-size: 14px;
          color: #495057;
        }
        .timeline-section {
          background: white;
          padding: 20px;
          border-radius: 8px;
          border: 1px solid #dee2e6;
          margin-bottom: 30px;
        }
        .timeline {
          margin-top: 20px;
          position: relative;
          padding-left: 30px;
        }
        .timeline::before {
          content: '';
          position: absolute;
          left: 10px;
          top: 0;
          bottom: 0;
          width: 2px;
          background: #dee2e6;
        }
        .timeline-item {
          position: relative;
          margin-bottom: 20px;
        }
        .timeline-marker {
          position: absolute;
          left: -24px;
          top: 5px;
          width: 12px;
          height: 12px;
          border-radius: 50%;
          background: #6c757d;
          border: 2px solid white;
        }
        .timeline-item.summary .timeline-marker {
          background: #ffc107;
        }
        .timeline-item.current .timeline-marker {
          background: #28a745;
        }
        .timeline-content strong {
          display: block;
          margin-bottom: 5px;
          color: #212529;
        }
        .timeline-content p {
          margin: 0;
          font-size: 13px;
          color: #6c757d;
        }
        .export-section {
          text-align: center;
          padding: 20px;
          background: #f8f9fa;
          border-radius: 8px;
        }
        .export-button {
          padding: 12px 30px;
          background: #007bff;
          color: white;
          border: none;
          border-radius: 4px;
          cursor: pointer;
          font-size: 14px;
          font-weight: 500;
        }
        .export-button:disabled {
          background: #6c757d;
          cursor: not-allowed;
        }
        .export-description {
          margin-top: 10px;
          font-size: 13px;
          color: #6c757d;
        }
      `}</style>
    </div>
  );
};
