import os
import time
import logging
import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Optional
import anthropic
import openai
import httpx

logger = logging.getLogger(__name__)


class ProviderType(str, Enum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    GEMINI = "gemini"
    AZURE_OPENAI = "azure_openai"
    OLLAMA = "ollama"
    CUSTOM = "custom"


@dataclass
class ProviderConfig:
    """Configuration for an LLM provider"""
    provider_type: ProviderType
    api_key_env: str  # Name of environment variable containing API key
    model: str
    base_url: Optional[str] = None
    max_retries: int = 3
    timeout_seconds: float = 120.0
    cost_per_1k_input: float = 0.0
    cost_per_1k_output: float = 0.0
    
    def get_api_key(self) -> str:
        """Get API key from environment variable"""
        return os.getenv(self.api_key_env, "")


class LLMProvider(ABC):
    """Abstract base class for LLM providers"""
    
    @abstractmethod
    async def complete(self, system: str, messages: list[dict], max_tokens: int = 4096) -> str:
        """Generate completion"""
        pass
    
    @abstractmethod
    def get_model_name(self) -> str:
        """Get model name"""
        pass


class AnthropicProvider(LLMProvider):
    """Anthropic Claude provider"""
    
    def __init__(self, config: ProviderConfig):
        self.config = config
        api_key = config.get_api_key()
        if not api_key:
            raise ValueError(f"API key not found in environment variable: {config.api_key_env}")
        self.client = anthropic.AsyncAnthropic(api_key=api_key)
    
    async def complete(self, system: str, messages: list[dict], max_tokens: int = 4096) -> str:
        """Generate completion using Anthropic API with prompt caching"""
        try:
            # Add cache_control to system prompt for prompt caching
            # This caches the system prompt across requests, reducing costs by 40-60%
            response = await self.client.messages.create(
                model=self.config.model,
                max_tokens=max_tokens,
                system=[
                    {
                        "type": "text",
                        "text": system,
                        "cache_control": {"type": "ephemeral"}
                    }
                ],
                messages=messages,
                timeout=self.config.timeout_seconds
            )
            return response.content[0].text
        except Exception as e:
            logger.error(f"Anthropic API error: {e}")
            raise
    
    def get_model_name(self) -> str:
        return self.config.model


class GeminiProvider(LLMProvider):
    """Google Gemini provider"""
    
    def __init__(self, config: ProviderConfig):
        self.config = config
        api_key = config.get_api_key()
        if not api_key:
            raise ValueError(f"API key not found in environment variable: {config.api_key_env}")
        
        try:
            import google.generativeai as genai
            genai.configure(api_key=api_key)
            self.model = genai.GenerativeModel(config.model)
        except ImportError:
            raise ImportError("google-generativeai package not installed. Install with: pip install google-generativeai")
    
    async def complete(self, system: str, messages: list[dict], max_tokens: int = 4096) -> str:
        """Generate completion using Gemini API"""
        try:
            # Gemini uses a different format - combine system + messages
            prompt_parts = [system]
            for msg in messages:
                role = msg.get("role", "user")
                content = msg.get("content", "")
                prompt_parts.append(f"{role}: {content}")
            
            full_prompt = "\n\n".join(prompt_parts)
            
            # Gemini is synchronous, so we need to run in executor
            import asyncio
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.model.generate_content(full_prompt)
            )
            return response.text
        except Exception as e:
            logger.error(f"Gemini API error: {e}")
            raise
    
    def get_model_name(self) -> str:
        return self.config.model


class OpenAICompatibleProvider(LLMProvider):
    """OpenAI-compatible provider (OpenAI, DeepSeek, Ollama, Azure, custom)"""
    
    BASE_URLS = {
        ProviderType.OPENAI: "https://api.openai.com/v1",
        ProviderType.DEEPSEEK: "https://api.deepseek.com/v1",
        ProviderType.OLLAMA: "http://localhost:11434/v1",
        ProviderType.AZURE_OPENAI: None,  # Must be provided in config
        ProviderType.CUSTOM: None  # Must be provided in config
    }
    
    def __init__(self, config: ProviderConfig):
        self.config = config
        base_url = config.base_url or self.BASE_URLS.get(config.provider_type)
        
        # Get API key from environment
        api_key = config.get_api_key()
        if not api_key:
            # Ollama doesn't require a real API key
            if config.provider_type == ProviderType.OLLAMA:
                api_key = "ollama"
            else:
                raise ValueError(f"API key not found in environment variable: {config.api_key_env}")
        
        self.client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=config.timeout_seconds,
            max_retries=0  # We handle retries at circuit breaker level
        )
    
    async def complete(self, system: str, messages: list[dict], max_tokens: int = 4096) -> str:
        """Generate completion using OpenAI-compatible API.

        For DeepSeek: adds prefix caching marker to the system message.
        Why: DeepSeek charges 10% of normal price for cached prefix tokens.
        System prompts are 1500-3000 tokens and identical across calls in a session.
        Marking them cacheable saves 50-90% on system prompt token costs.
        The static system prompt must be at the TOP of the message list for caching to work.
        """
        try:
            is_deepseek = (
                self.config.provider_type == ProviderType.DEEPSEEK
                or (self.config.base_url and "deepseek.com" in self.config.base_url)
            )

            if is_deepseek:
                # DeepSeek prefix caching: wrap system content in cache_control block
                # The system message must be first and contain the static content.
                # Dynamic content (task description, error) goes in the user messages.
                full_messages = [
                    {
                        "role": "system",
                        "content": [
                            {
                                "type": "text",
                                "text": system,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                    }
                ] + messages
                logger.debug("[prefix-cache] DeepSeek prefix caching enabled for this call")
            else:
                full_messages = [{"role": "system", "content": system}] + messages

            response = await self.client.chat.completions.create(
                model=self.config.model,
                messages=full_messages,
                max_tokens=max_tokens
            )

            # Log cache hit stats if available (DeepSeek returns prompt_cache_hit_tokens)
            usage = getattr(response, "usage", None)
            if usage and hasattr(usage, "prompt_cache_hit_tokens") and usage.prompt_cache_hit_tokens:
                logger.info(
                    f"[prefix-cache] Cache hit: {usage.prompt_cache_hit_tokens} tokens "
                    f"(saved ~{usage.prompt_cache_hit_tokens * self.config.cost_per_1k_input / 1000 * 0.9:.5f} USD)"
                )

            return response.choices[0].message.content
        except Exception as e:
            logger.error(f"OpenAI-compatible API error: {e}")
            raise

    async def complete_stream(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int = 4096,
        on_token: callable = None,
    ) -> str:
        """Streaming completion — yields tokens as they arrive.

        Why streaming matters for UX: without streaming, the user sees nothing
        for 10-30 seconds then the full response appears at once. With streaming,
        tokens appear word-by-word, making Foreman feel alive and responsive.

        Args:
            system: system prompt
            messages: conversation messages
            max_tokens: max tokens to generate
            on_token: optional callback called with each token string as it arrives
                      signature: on_token(token: str) -> None

        Returns:
            Complete response string (same as complete())
        """
        try:
            is_deepseek = (
                self.config.provider_type == ProviderType.DEEPSEEK
                or (self.config.base_url and "deepseek.com" in self.config.base_url)
            )

            if is_deepseek:
                full_messages = [
                    {
                        "role": "system",
                        "content": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                    }
                ] + messages
            else:
                full_messages = [{"role": "system", "content": system}] + messages

            # stream=True enables token-by-token delivery
            stream = await self.client.chat.completions.create(
                model=self.config.model,
                messages=full_messages,
                max_tokens=max_tokens,
                stream=True,
            )

            full_response = []
            async for chunk in stream:
                delta = chunk.choices[0].delta if chunk.choices else None
                if delta and delta.content:
                    token = delta.content
                    full_response.append(token)
                    if on_token:
                        try:
                            on_token(token)
                        except Exception as _e:
                            logger.debug(f"[stream] on_token callback error: {_e}")

            return "".join(full_response)

        except Exception as e:
            logger.error(f"[stream] Streaming completion error: {e}")
            # Fall back to non-streaming
            logger.info("[stream] Falling back to non-streaming completion")
            return await self.complete(system, messages, max_tokens)
    
    def get_model_name(self) -> str:
        return self.config.model


class CircuitBreaker:
    """Circuit breaker for provider failure handling"""
    
    FAILURE_THRESHOLD = 3
    RECOVERY_TIMEOUT = 60  # seconds
    
    def __init__(self):
        self.state: dict[str, str] = {}  # provider_name → closed|open|half-open
        self.failure_count: dict[str, int] = {}
        self.last_failure_time: dict[str, float] = {}
    
    def is_available(self, provider_name: str) -> bool:
        """Check if provider is available"""
        state = self.state.get(provider_name, "closed")
        
        if state == "closed":
            return True
        
        if state == "open":
            # Check if recovery timeout has passed
            last_failure = self.last_failure_time.get(provider_name, 0)
            if time.time() - last_failure >= self.RECOVERY_TIMEOUT:
                logger.info(f"Circuit breaker entering half-open state: {provider_name}")
                self.state[provider_name] = "half-open"
                return True
            return False
        
        if state == "half-open":
            return True
        
        return False
    
    def record_success(self, provider_name: str):
        """Record successful call"""
        if provider_name in self.state:
            if self.state[provider_name] == "half-open":
                logger.info(f"Circuit breaker closing: {provider_name}")
                self.state[provider_name] = "closed"
            self.failure_count[provider_name] = 0
    
    def record_failure(self, provider_name: str):
        """Record failed call"""
        self.failure_count[provider_name] = self.failure_count.get(provider_name, 0) + 1
        self.last_failure_time[provider_name] = time.time()
        
        if self.failure_count[provider_name] >= self.FAILURE_THRESHOLD:
            logger.warning(f"Circuit breaker opening: {provider_name} (failures: {self.failure_count[provider_name]})")
            self.state[provider_name] = "open"


class ProviderRegistry:
    """Registry for managing multiple LLM providers"""
    
    def __init__(self):
        self.providers: dict[str, LLMProvider] = {}
        self.configs: dict[str, ProviderConfig] = {}
        self.role_assignments: dict[str, str] = {}
        self.fallback_chains: dict[str, list[str]] = {}
        self.circuit_breaker = CircuitBreaker()
    
    def register(self, name: str, config: ProviderConfig):
        """Register a provider"""
        logger.info(f"Registering provider: {name} ({config.provider_type}, {config.model})")
        
        if config.provider_type == ProviderType.ANTHROPIC:
            provider = AnthropicProvider(config)
        elif config.provider_type == ProviderType.GEMINI:
            provider = GeminiProvider(config)
        else:
            # OpenAI-compatible (OpenAI, DeepSeek, Ollama, Azure, custom)
            provider = OpenAICompatibleProvider(config)
        
        self.providers[name] = provider
        self.configs[name] = config
    
    def assign_role(self, role: str, provider_name: str):
        """Assign a role to a provider"""
        if provider_name not in self.providers:
            raise ValueError(f"Provider {provider_name} not registered")
        self.role_assignments[role] = provider_name
        logger.info(f"Role assignment: {role} → {provider_name}")
    
    def set_fallback_chain(self, role: str, provider_names: list[str]):
        """Set fallback chain for a role"""
        for name in provider_names:
            if name not in self.providers:
                raise ValueError(f"Provider {name} not registered")
        self.fallback_chains[role] = provider_names
        logger.info(f"Fallback chain for {role}: {' → '.join(provider_names)}")
    
    def get(self, role: str) -> LLMProvider:
        """Get provider for role"""
        provider_name = self.role_assignments.get(role)
        if not provider_name:
            raise ValueError(f"No provider assigned to role: {role}")
        return self.providers[provider_name]
    
    async def complete_with_fallback(self, role: str, system: str, messages: list[dict], max_tokens: int = 4096) -> str:
        """Complete with fallback chain"""
        # Get fallback chain or use primary provider
        chain = self.fallback_chains.get(role, [self.role_assignments.get(role)])

        if not chain or not chain[0]:
            raise ValueError(f"No provider configured for role: {role}")

        last_error = None

        for provider_name in chain:
            # Check circuit breaker
            if not self.circuit_breaker.is_available(provider_name):
                logger.warning(f"Provider {provider_name} circuit open, trying next in chain")
                continue

            try:
                provider = self.providers[provider_name]
                logger.debug(f"Attempting completion with {provider_name}")
                result = await provider.complete(system, messages, max_tokens)
                self.circuit_breaker.record_success(provider_name)
                return result
            except Exception as e:
                logger.error(f"Provider {provider_name} failed: {e}")
                self.circuit_breaker.record_failure(provider_name)
                last_error = e

        # All providers failed
        raise Exception(f"All providers in fallback chain failed for role {role}: {last_error}")

    async def complete_stream_with_fallback(
        self,
        role: str,
        system: str,
        messages: list[dict],
        max_tokens: int = 4096,
        on_token: callable = None,
    ) -> str:
        """Streaming completion with fallback chain.

        Calls complete_stream() on the primary provider. If the provider
        doesn't support streaming or fails, falls back to non-streaming complete().

        Args:
            on_token: callback called with each token as it arrives.
                      The caller (e.g. websocket handler) uses this to push
                      token_stream events to the frontend in real time.

        Returns:
            Complete response string.
        """
        chain = self.fallback_chains.get(role, [self.role_assignments.get(role)])
        if not chain or not chain[0]:
            raise ValueError(f"No provider configured for role: {role}")

        last_error = None
        for provider_name in chain:
            if not self.circuit_breaker.is_available(provider_name):
                continue
            try:
                provider = self.providers[provider_name]
                # Use complete_stream if available, else fall back to complete
                if hasattr(provider, "complete_stream"):
                    result = await provider.complete_stream(system, messages, max_tokens, on_token)
                else:
                    result = await provider.complete(system, messages, max_tokens)
                self.circuit_breaker.record_success(provider_name)
                return result
            except Exception as e:
                logger.error(f"Provider {provider_name} streaming failed: {e}")
                self.circuit_breaker.record_failure(provider_name)
                last_error = e

        raise Exception(f"All providers failed for streaming role {role}: {last_error}")
    
    @classmethod
    def from_settings(cls, settings_path: str) -> "ProviderRegistry":
        """Load registry from settings.json"""
        import json
        
        with open(settings_path, "r") as f:
            settings = json.load(f)
        
        registry = cls()
        
        # Register providers
        for name, config_dict in settings.get("providers", {}).items():
            # Get API key environment variable name
            api_key_env = config_dict.get("api_key_env", "")
            
            config = ProviderConfig(
                provider_type=ProviderType(config_dict["type"]),
                api_key_env=api_key_env,
                model=config_dict["model"],
                base_url=config_dict.get("base_url"),
                timeout_seconds=config_dict.get("timeout_seconds", 120.0),
                cost_per_1k_input=config_dict.get("cost_per_1k_input", 0.0),
                cost_per_1k_output=config_dict.get("cost_per_1k_output", 0.0)
            )
            
            try:
                registry.register(name, config)
            except ValueError as e:
                logger.warning(f"Skipping provider {name}: {e}")
                continue
        
        # Assign roles
        for role, provider_name in settings.get("role_assignments", {}).items():
            if provider_name in registry.providers:
                registry.assign_role(role, provider_name)
        
        # Set fallback chains
        for role, chain in settings.get("fallback_chain", {}).items():
            # Filter out providers that weren't registered
            valid_chain = [p for p in chain if p in registry.providers]
            if valid_chain:
                registry.set_fallback_chain(role, valid_chain)
        
        return registry
    
    async def validate_all_providers(self):
        """Validate all providers are accessible"""
        logger.info("Validating providers...")
        
        for name, provider in self.providers.items():
            config = self.configs[name]
            
            # Check Ollama models
            if config.provider_type == ProviderType.OLLAMA:
                try:
                    async with httpx.AsyncClient() as client:
                        response = await client.get(f"{config.base_url or 'http://localhost:11434'}/api/tags")
                        if response.status_code == 200:
                            models = response.json().get("models", [])
                            model_names = [m["name"] for m in models]
                            if config.model not in model_names:
                                logger.warning(f"Ollama model {config.model} not found. Run: ollama pull {config.model}")
                        else:
                            logger.warning(f"Ollama not accessible: {response.status_code}")
                except Exception as e:
                    logger.warning(f"Failed to validate Ollama: {e}")
        
        # Check ChromaDB
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get("http://localhost:8001/api/v1/heartbeat", timeout=3.0)
                if response.status_code == 200:
                    logger.info("ChromaDB is accessible")
                else:
                    logger.warning("ChromaDB not accessible - will use grep fallback")
        except Exception as e:
            logger.warning(f"ChromaDB not accessible: {e} - will use grep fallback")
