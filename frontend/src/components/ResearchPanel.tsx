import React, { useState, useEffect } from 'react';

interface ResearchResult {
  query: string;
  summary: string;
  code_examples: string[];
  sources: string[];
  confidence: number;
  method: string;
  cached: boolean;
  research_time: number;
}

interface CachedQuery {
  query: string;
  method: string;
  cached_at: number;
}

interface ResearchPanelProps {
  sessionId: string;
}

export const ResearchPanel: React.FC<ResearchPanelProps> = ({ sessionId }) => {
  const [cachedQueries, setCachedQueries] = useState<CachedQuery[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchContext, setSearchContext] = useState('');
  const [searchResult, setSearchResult] = useState<ResearchResult | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    loadCachedQueries();
  }, []);

  const loadCachedQueries = async () => {
    try {
      const response = await fetch('/api/research/cache');
      const data = await response.json();
      setCachedQueries(data.cached_queries || []);
    } catch (err) {
      console.error('Failed to load cached queries:', err);
    }
  };

  const handleSearch = async () => {
    if (!searchQuery.trim()) {
      setError('Please enter a search query');
      return;
    }

    setIsSearching(true);
    setError(null);
    setSearchResult(null);

    try {
      const response = await fetch(`/api/sessions/${sessionId}/research`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: searchQuery,
          context: searchContext
        })
      });

      if (!response.ok) {
        throw new Error('Research failed');
      }

      const result = await response.json();
      setSearchResult(result);
      loadCachedQueries(); // Refresh cache
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Research failed');
    } finally {
      setIsSearching(false);
    }
  };

  const clearCache = async () => {
    try {
      await fetch('/api/research/cache', { method: 'DELETE' });
      setCachedQueries([]);
      setSearchResult(null);
    } catch (err) {
      console.error('Failed to clear cache:', err);
    }
  };

  return (
    <div className="research-panel">
      <h2>Research Worker</h2>
      
      {/* Manual Search Box */}
      <div className="search-box">
        <h3>Manual Research Query</h3>
        <input
          type="text"
          placeholder="Enter technical question..."
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          className="search-input"
        />
        <textarea
          placeholder="Context (optional)..."
          value={searchContext}
          onChange={(e) => setSearchContext(e.target.value)}
          className="search-context"
          rows={3}
        />
        <button 
          onClick={handleSearch} 
          disabled={isSearching}
          className="search-button"
        >
          {isSearching ? 'Searching...' : 'Search'}
        </button>
      </div>

      {/* Error Display */}
      {error && (
        <div className="error-message">
          {error}
        </div>
      )}

      {/* Search Result */}
      {searchResult && (
        <div className="search-result">
          <h3>Result</h3>
          <div className="result-meta">
            <span>Method: {searchResult.method}</span>
            <span>Confidence: {(searchResult.confidence * 100).toFixed(0)}%</span>
            <span>Time: {searchResult.research_time.toFixed(2)}s</span>
            {searchResult.cached && <span className="cached-badge">CACHED</span>}
          </div>
          <div className="result-summary">
            <h4>Summary:</h4>
            <p>{searchResult.summary}</p>
          </div>
          {searchResult.code_examples.length > 0 && (
            <div className="result-examples">
              <h4>Code Examples:</h4>
              {searchResult.code_examples.map((example, idx) => (
                <pre key={idx}><code>{example}</code></pre>
              ))}
            </div>
          )}
          {searchResult.sources.length > 0 && (
            <div className="result-sources">
              <h4>Sources:</h4>
              <ul>
                {searchResult.sources.map((source, idx) => (
                  <li key={idx}>{source}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Cached Queries */}
      <div className="cached-queries">
        <div className="cache-header">
          <h3>Cached Queries ({cachedQueries.length})</h3>
          {cachedQueries.length > 0 && (
            <button onClick={clearCache} className="clear-cache-button">
              Clear Cache
            </button>
          )}
        </div>
        {cachedQueries.length === 0 ? (
          <p className="no-cache">No cached queries yet</p>
        ) : (
          <ul className="cache-list">
            {cachedQueries.map((item, idx) => (
              <li key={idx} className="cache-item">
                <span className="cache-query">{item.query}</span>
                <span className="cache-method">{item.method}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <style jsx>{`
        .research-panel {
          padding: 20px;
        }
        .search-box {
          margin-bottom: 30px;
          padding: 20px;
          background: #f5f5f5;
          border-radius: 8px;
        }
        .search-input {
          width: 100%;
          padding: 10px;
          margin-bottom: 10px;
          border: 1px solid #ddd;
          border-radius: 4px;
          font-size: 14px;
        }
        .search-context {
          width: 100%;
          padding: 10px;
          margin-bottom: 10px;
          border: 1px solid #ddd;
          border-radius: 4px;
          font-size: 14px;
          font-family: monospace;
        }
        .search-button {
          padding: 10px 20px;
          background: #007bff;
          color: white;
          border: none;
          border-radius: 4px;
          cursor: pointer;
        }
        .search-button:disabled {
          background: #ccc;
          cursor: not-allowed;
        }
        .error-message {
          padding: 10px;
          background: #fee;
          color: #c00;
          border-radius: 4px;
          margin-bottom: 20px;
        }
        .search-result {
          margin-bottom: 30px;
          padding: 20px;
          background: white;
          border: 1px solid #ddd;
          border-radius: 8px;
        }
        .result-meta {
          display: flex;
          gap: 15px;
          margin-bottom: 15px;
          font-size: 12px;
          color: #666;
        }
        .cached-badge {
          background: #28a745;
          color: white;
          padding: 2px 8px;
          border-radius: 3px;
        }
        .result-summary, .result-examples, .result-sources {
          margin-top: 15px;
        }
        pre {
          background: #f8f8f8;
          padding: 10px;
          border-radius: 4px;
          overflow-x: auto;
        }
        .cached-queries {
          margin-top: 30px;
        }
        .cache-header {
          display: flex;
          justify-content: space-between;
          align-items: center;
          margin-bottom: 15px;
        }
        .clear-cache-button {
          padding: 5px 15px;
          background: #dc3545;
          color: white;
          border: none;
          border-radius: 4px;
          cursor: pointer;
          font-size: 12px;
        }
        .no-cache {
          color: #999;
          font-style: italic;
        }
        .cache-list {
          list-style: none;
          padding: 0;
        }
        .cache-item {
          padding: 10px;
          background: #f9f9f9;
          border: 1px solid #eee;
          border-radius: 4px;
          margin-bottom: 5px;
          display: flex;
          justify-content: space-between;
        }
        .cache-query {
          flex: 1;
        }
        .cache-method {
          font-size: 11px;
          color: #666;
          background: #e9ecef;
          padding: 2px 8px;
          border-radius: 3px;
        }
      `}</style>
    </div>
  );
};
