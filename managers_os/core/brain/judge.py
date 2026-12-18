import json
import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class EvaluationResult:
    """Result of Brain's evaluation"""
    verdict: str  # PASS | FAIL
    scores: dict  # {requirement_match, code_quality, test_coverage, integration_safety}
    correction_instruction: Optional[str] = None
    summary: Optional[str] = None


@dataclass
class JudgmentResult:
    """Simple judgment result"""
    approved: bool
    feedback: str
    scores: Optional[dict] = None


class Judge:
    """Brain's judgment component (LLM-as-Judge)"""
    
    def __init__(self, registry):
        self.registry = registry
    
    async def evaluate(
        self,
        task: dict,
        worker_output: dict,
        spec_content: str,
        memory_content: str
    ) -> EvaluationResult:
        """Evaluate worker output against spec"""
        
        # Build evaluation prompt
        system_prompt = """You are evaluating worker output for a software task.

Score each dimension 0-10:
1. REQUIREMENT_MATCH: Does this do exactly what the spec says?
2. CODE_QUALITY: Is this production-ready, maintainable code?
3. TEST_COVERAGE: Do the tests actually test the requirement?
4. INTEGRATION_SAFETY: Could this break any other completed task?

If all scores >= 7:
{"verdict": "PASS", "scores": {...}, "summary": "what was built"}

If any score < 7:
{"verdict": "FAIL", "scores": {...}, "correction_instruction": "specific actionable fix"}

CRITICAL: "0 errors" in tests does NOT equal PASS. Check if tests test the RIGHT things.
CRITICAL: Check sanitization warnings — explain any that concern you.

Output ONLY JSON, no other text."""
        
        # Build context
        files_diff = "\n\n".join([
            f"### {path}\n```\n{content[:1000]}\n```"
            for path, content in worker_output.get("files_written", {}).items()
        ])
        
        warnings_str = json.dumps(worker_output.get("sanitization_warnings", {}), indent=2)
        
        user_content = f"""# Task: {task['title']}

## Original Requirement (from SPEC.md)
{task['description']}

## Worker Output Summary
{worker_output.get('output_summary', '')}

## Files Modified
{files_diff}

## Sanitization Warnings
{warnings_str}

## Project Memory
{memory_content[:500]}
"""
        
        messages = [{"role": "user", "content": user_content}]
        
        response = await self.registry.complete_with_fallback(
            "brain", system_prompt, messages, max_tokens=2048
        )
        
        # Parse JSON response
        try:
            # Extract JSON
            json_start = response.find("{")
            json_end = response.rfind("}") + 1
            if json_start >= 0 and json_end > json_start:
                json_str = response[json_start:json_end]
                result_data = json.loads(json_str)
                
                return EvaluationResult(
                    verdict=result_data.get("verdict", "FAIL"),
                    scores=result_data.get("scores", {}),
                    correction_instruction=result_data.get("correction_instruction"),
                    summary=result_data.get("summary")
                )
            else:
                logger.error("No JSON found in judge response")
                return EvaluationResult(
                    verdict="FAIL",
                    scores={},
                    correction_instruction="Failed to parse evaluation response"
                )
        
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse judge response: {e}")
            return EvaluationResult(
                verdict="FAIL",
                scores={},
                correction_instruction="Failed to parse evaluation response"
            )

    async def evaluate_worker_output(
        self,
        task: dict,
        files_written: dict,
        spec: str,
        session_id: str = "unknown"
    ) -> JudgmentResult:
        """Simplified evaluation for worker output
        
        FEATURE 1: Now includes token counting and cost tracking
        """
        
        # Build evaluation prompt
        system_prompt = """IMPORTANT EVALUATION RULE: Your job is to verify that code is FUNCTIONALLY CORRECT, not to enforce style preferences. If code works correctly and produces the right output, you MUST approve it. Specifically you must NEVER reject code for these reasons:
- Using subprocess in tests (this is valid functional testing)
- Preferring a different code structure than what was written
- Missing comments or documentation
- Not following a specific design pattern
- Code output contains deprecation warnings or DeprecationWarning lines — deprecated code is functional code. Warnings mean "this works today." Only reject if the code raises an actual Exception that prevents execution.
- Code uses an older but valid API of any library — functionality is what matters, not which version of an API is used
- Output mixes warnings with correct results — if the final output is correct, the task passes regardless of warning messages printed alongside it
- Program output is empty when the task involves creating model files, schema files, configuration files, or utility modules that are not independently executable. Library code (classes, functions, Pydantic models, database schemas) does not need a __main__ block or runtime output to be correct — it is meant to be imported, not run directly. If lint passes and the code is syntactically valid, approve it.
- Files that define classes or functions but have no if __name__ == '__main__' block are correct Python — they are library files meant to be imported, not run directly

You MAY only reject code for these reasons:
- Code has syntax errors that prevent it from running
- Code produces wrong output when executed
- Code is missing a required feature that the task explicitly requires
- Code raises an unhandled Exception that crashes execution (this is different from a Warning — Exceptions stop execution, Warnings do not)

You are evaluating code generated by a worker against a specification.

Evaluate:
1. Does the code match the task requirements?
2. Does the code run without syntax errors?
3. Would the code produce correct output when executed?

Respond with JSON:
{"approved": true/false, "feedback": "brief explanation"}

Be lenient - if the code is reasonable and matches the requirements, approve it."""
        
        # Build context
        files_str = "\n\n".join([
            f"### {path}\n```\n{content}\n```"
            for path, content in files_written.items()
        ])
        
        user_content = f"""# Task: {task['title']}

## Description
{task['description']}

## Generated Files
{files_str}

## Specification Context
{spec[:1000]}
"""
        
        messages = [{"role": "user", "content": user_content}]
        
        # FEATURE 1: Token counting and cost logging
        import time
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        
        estimated_tokens = (len(system_prompt) + len(user_content)) // 4
        estimated_cost = estimated_tokens * 0.0000025  # gpt-4o input rate
        logger.info(f"LLM call token estimate: {estimated_tokens} tokens (${estimated_cost:.6f})")
        
        cost_tracker = get_cost_tracker()
        profiler = get_performance_profiler()
        
        start_time = time.time()
        
        try:
            response = await self.registry.complete_with_fallback(
                "brain", system_prompt, messages, max_tokens=512
            )
            
            # Record timing and cost
            duration = time.time() - start_time
            profiler.record_timing(session_id, task.get("id", "unknown"), "judge_evaluate", duration)
            
            estimated_output_tokens = len(response) // 4
            cost_tracker.record_call(
                worker_id="judge",
                task_id=task.get("id", "unknown"),
                session_id=session_id,
                model_name="gpt-4o",
                input_tokens=estimated_tokens,
                output_tokens=estimated_output_tokens,
                operation="judge_evaluate"
            )
            
            # Parse JSON response
            json_start = response.find("{")
            json_end = response.rfind("}") + 1
            if json_start >= 0 and json_end > json_start:
                json_str = response[json_start:json_end]
                result_data = json.loads(json_str)

                return JudgmentResult(
                    approved=result_data.get("approved", False),
                    feedback=result_data.get("feedback", "No feedback provided")
                )
            else:
                # Cannot parse LLM response — reject rather than silently approve.
                # Why: silent approval on parse failure hides real problems. A parse
                # failure means the LLM returned something unexpected; safer to reject
                # and let self-healing retry than to ship broken code.
                logger.warning("[judge] Could not parse LLM response — defaulting to REJECTED")
                return JudgmentResult(
                    approved=False,
                    feedback="Judge could not parse LLM response — treating as rejection. Worker should retry."
                )

        except Exception as e:
            logger.error(f"Judge evaluation failed: {e}", exc_info=True)
            return JudgmentResult(
                approved=False,
                feedback=f"Judge evaluation failed: {e} — treating as rejection."
            )
