import React, { useState, useEffect } from 'react';

interface Skill {
  id: string;
  name: string;
  description: string;
  problem_pattern: string;
  language: string;
  tags: string[];
  solution: string;
  verified: boolean;
  success_count: number;
  failure_count: number;
  success_rate: number;
  last_used: number;
  source: string;
}

export const SkillsPanel: React.FC = () => {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [filteredSkills, setFilteredSkills] = useState<Skill[]>([]);
  const [languageFilter, setLanguageFilter] = useState<string>('all');
  const [tagFilter, setTagFilter] = useState<string>('');
  const [selectedSkill, setSelectedSkill] = useState<any>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    loadSkills();
  }, []);

  useEffect(() => {
    filterSkills();
  }, [skills, languageFilter, tagFilter]);

  const loadSkills = async () => {
    try {
      const response = await fetch('/api/skills');
      const data = await response.json();
      setSkills(data.skills || []);
      setLoading(false);
    } catch (err) {
      console.error('Failed to load skills:', err);
      setLoading(false);
    }
  };

  const filterSkills = () => {
    let filtered = skills;

    if (languageFilter !== 'all') {
      filtered = filtered.filter(s => s.language === languageFilter);
    }

    if (tagFilter) {
      filtered = filtered.filter(s => 
        s.tags.some(tag => tag.toLowerCase().includes(tagFilter.toLowerCase()))
      );
    }

    setFilteredSkills(filtered);
  };

  const viewSkillDetail = async (skillId: string) => {
    try {
      const response = await fetch(`/api/skills/${skillId}`);
      const skill = await response.json();
      setSelectedSkill(skill);
    } catch (err) {
      console.error('Failed to load skill detail:', err);
    }
  };

  const deleteSkill = async (skillId: string) => {
    if (!confirm('Are you sure you want to delete this skill?')) {
      return;
    }

    try {
      await fetch(`/api/skills/${skillId}`, { method: 'DELETE' });
      setSkills(skills.filter(s => s.id !== skillId));
      if (selectedSkill?.id === skillId) {
        setSelectedSkill(null);
      }
    } catch (err) {
      console.error('Failed to delete skill:', err);
    }
  };

  const languages = ['all', ...Array.from(new Set(skills.map(s => s.language)))];

  return (
    <div className="skills-panel">
      <h2>Skills Registry ({skills.length} skills)</h2>

      {/* Filters */}
      <div className="filters">
        <div className="filter-group">
          <label>Language:</label>
          <select 
            value={languageFilter} 
            onChange={(e) => setLanguageFilter(e.target.value)}
          >
            {languages.map(lang => (
              <option key={lang} value={lang}>{lang}</option>
            ))}
          </select>
        </div>
        <div className="filter-group">
          <label>Tag:</label>
          <input
            type="text"
            placeholder="Filter by tag..."
            value={tagFilter}
            onChange={(e) => setTagFilter(e.target.value)}
          />
        </div>
      </div>

      {loading ? (
        <p>Loading skills...</p>
      ) : filteredSkills.length === 0 ? (
        <p className="no-skills">No skills found</p>
      ) : (
        <div className="skills-container">
          {/* Skills Table */}
          <div className="skills-table">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Description</th>
                  <th>Language</th>
                  <th>Tags</th>
                  <th>Success Rate</th>
                  <th>Uses</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredSkills.map(skill => (
                  <tr key={skill.id}>
                    <td>
                      <button 
                        className="skill-name-button"
                        onClick={() => viewSkillDetail(skill.id)}
                      >
                        {skill.name}
                      </button>
                    </td>
                    <td className="description-cell">
                      {skill.description || 'No description'}
                    </td>
                    <td>{skill.language}</td>
                    <td>
                      <div className="tags">
                        {skill.tags.map(tag => (
                          <span key={tag} className="tag">{tag}</span>
                        ))}
                      </div>
                    </td>
                    <td>
                      <span className={`success-rate ${skill.success_rate > 0.7 ? 'high' : skill.success_rate > 0.4 ? 'medium' : 'low'}`}>
                        {(skill.success_rate * 100).toFixed(0)}%
                      </span>
                    </td>
                    <td>{skill.success_count + skill.failure_count}</td>
                    <td>
                      <button 
                        className="delete-button"
                        onClick={() => deleteSkill(skill.id)}
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Skill Detail */}
          {selectedSkill && (
            <div className="skill-detail">
              <div className="detail-header">
                <h3>{selectedSkill.name}</h3>
                <button onClick={() => setSelectedSkill(null)}>Close</button>
              </div>
              <div className="detail-content">
                <div className="detail-row">
                  <strong>Problem Pattern:</strong>
                  <span>{selectedSkill.problem_pattern}</span>
                </div>
                <div className="detail-row">
                  <strong>Language:</strong>
                  <span>{selectedSkill.language}</span>
                </div>
                <div className="detail-row">
                  <strong>Tags:</strong>
                  <div className="tags">
                    {selectedSkill.tags.map((tag: string) => (
                      <span key={tag} className="tag">{tag}</span>
                    ))}
                  </div>
                </div>
                <div className="detail-row">
                  <strong>Solution:</strong>
                  <p>{selectedSkill.solution}</p>
                </div>
                {selectedSkill.code_example && (
                  <div className="detail-row">
                    <strong>Code Example:</strong>
                    <pre><code>{selectedSkill.code_example}</code></pre>
                  </div>
                )}
                <div className="detail-row">
                  <strong>Statistics:</strong>
                  <div>
                    Success: {selectedSkill.success_count} | 
                    Failure: {selectedSkill.failure_count} | 
                    Source: {selectedSkill.source}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      <style jsx>{`
        .skills-panel {
          padding: 20px;
        }
        .filters {
          display: flex;
          gap: 20px;
          margin-bottom: 20px;
          padding: 15px;
          background: #f5f5f5;
          border-radius: 8px;
        }
        .filter-group {
          display: flex;
          align-items: center;
          gap: 10px;
        }
        .filter-group label {
          font-weight: 500;
        }
        .filter-group select,
        .filter-group input {
          padding: 5px 10px;
          border: 1px solid #ddd;
          border-radius: 4px;
        }
        .no-skills {
          color: #999;
          font-style: italic;
          text-align: center;
          padding: 40px;
        }
        .skills-container {
          display: grid;
          grid-template-columns: 1fr 400px;
          gap: 20px;
        }
        .skills-table {
          overflow-x: auto;
        }
        table {
          width: 100%;
          border-collapse: collapse;
          background: white;
          border-radius: 8px;
          overflow: hidden;
        }
        th {
          background: #f8f9fa;
          padding: 12px;
          text-align: left;
          font-weight: 600;
          border-bottom: 2px solid #dee2e6;
        }
        td {
          padding: 12px;
          border-bottom: 1px solid #dee2e6;
        }
        .description-cell {
          max-width: 300px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          color: #666;
          font-size: 13px;
        }
        .skill-name-button {
          background: none;
          border: none;
          color: #007bff;
          cursor: pointer;
          text-decoration: underline;
          padding: 0;
          font-size: 14px;
        }
        .tags {
          display: flex;
          gap: 5px;
          flex-wrap: wrap;
        }
        .tag {
          background: #e9ecef;
          padding: 2px 8px;
          border-radius: 3px;
          font-size: 11px;
        }
        .success-rate {
          padding: 2px 8px;
          border-radius: 3px;
          font-weight: 500;
        }
        .success-rate.high {
          background: #d4edda;
          color: #155724;
        }
        .success-rate.medium {
          background: #fff3cd;
          color: #856404;
        }
        .success-rate.low {
          background: #f8d7da;
          color: #721c24;
        }
        .delete-button {
          padding: 4px 12px;
          background: #dc3545;
          color: white;
          border: none;
          border-radius: 4px;
          cursor: pointer;
          font-size: 12px;
        }
        .skill-detail {
          background: white;
          border: 1px solid #ddd;
          border-radius: 8px;
          padding: 20px;
          max-height: 600px;
          overflow-y: auto;
        }
        .detail-header {
          display: flex;
          justify-content: space-between;
          align-items: center;
          margin-bottom: 20px;
          padding-bottom: 10px;
          border-bottom: 2px solid #dee2e6;
        }
        .detail-header button {
          padding: 5px 15px;
          background: #6c757d;
          color: white;
          border: none;
          border-radius: 4px;
          cursor: pointer;
        }
        .detail-row {
          margin-bottom: 15px;
        }
        .detail-row strong {
          display: block;
          margin-bottom: 5px;
          color: #495057;
        }
        pre {
          background: #f8f8f8;
          padding: 10px;
          border-radius: 4px;
          overflow-x: auto;
          font-size: 12px;
        }
      `}</style>
    </div>
  );
};
