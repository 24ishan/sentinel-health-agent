"""
Nurse Chatbot API router.

Exposes the LangGraph agent via HTTP endpoints.

Each POST /chat call:
  1. Opens a DB session
  2. Builds MCP tools via PatientToolkit (class-based, session-scoped)
  3. Compiles the LangGraph graph (or reuses a cached graph per session)
  4. Invokes the graph with the nurse's message and session memory
  5. Returns the LLM response and tools used

DELETE /chat/{session_id} clears the in-memory conversation history.
GET    /chat/sessions     lists active session IDs.
"""

from asyncpg import PostgresError
from fastapi import APIRouter, HTTPException, Request
from httpx import HTTPStatusError, NetworkError, TimeoutException
from langchain_core.messages import HumanMessage
from ollama import ResponseError
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout

from app import setup_logging
from app.backend.model_gateway.budget import ModelUnavailable, model_budget
from app.backend.mcp_tools.patient_tools import PatientToolkit
from app.backend.schemas import ChatRequest, ChatResponse

logger = setup_logging()

router = APIRouter(prefix="/chat", tags=["Nurse Chatbot"])

# In-memory set of active session IDs (for the /sessions endpoint).
# MemorySaver already persists messages; this just tracks which sessions exist.
_active_sessions: set = set()


def _dependency_unavailable(exc: Exception) -> bool:
    if isinstance(exc, (DBAPIError, PostgresError)):
        if isinstance(exc, DBAPIError):
            if exc.connection_invalidated:
                return True
            exc = exc.orig
        # asyncpg and SQLAlchemy's asyncpg adapter both expose SQLSTATE.
        # Connection failures, exhausted connection slots and server shutdown.
        if getattr(exc, "sqlstate", None) in {
            "08000",
            "08001",
            "08003",
            "08004",
            "08006",
            "53300",
            "57P01",
            "57P02",
            "57P03",
        }:
            return True
    if isinstance(exc, (HTTPStatusError, ResponseError)):
        status = (
            exc.response.status_code
            if isinstance(exc, HTTPStatusError)
            else exc.status_code
        )
        return status in {408, 429, 502, 503, 504}
    return isinstance(
        exc,
        (
            ConnectionError,
            TimeoutError,
            NetworkError,
            TimeoutException,
            PoolTimeout,
            ModelUnavailable,
        ),
    )


@router.post("", response_model=ChatResponse)
async def nurse_chat(payload: ChatRequest, request: Request):
    """
    Send a nurse message about a specific patient to the LangGraph agent.

    The agent autonomously decides which tools to call (patient profile,
    medical history, recent alerts, knowledge base search) and returns a
    clinically grounded response.

    Args:
        payload: ChatRequest — patient_id, message, session_id
        request: FastAPI request used to access app-level shared state

    Returns:
        ChatResponse — LLM reply, patient_id, session_id, tools_used
    """
    session_factory = request.app.state.session_factory
    rag_service = request.app.state.rag_service

    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database not available")

    if rag_service is None:
        raise HTTPException(status_code=503, detail="Chat unavailable")

    tools_used: list[str] = []

    try:
        from app.backend.agent.chatbot_graph import ChatbotGraphBuilder

        async with model_budget(90), session_factory() as session:
            # Build tools scoped to this DB session
            tools = PatientToolkit(session, rag_service).get_tools()

            # Reuse a compiled graph if the session already exists,
            # otherwise build a new one (MemorySaver is inside the compiled graph)
            graph_cache: dict = request.app.state.chatbot_graphs
            if payload.session_id not in graph_cache:
                gateway = getattr(rag_service, "gateway", None)
                options = {} if gateway is None else {"gateway": gateway}
                graph_cache[payload.session_id] = ChatbotGraphBuilder(
                    tools, **options
                ).build()
                _active_sessions.add(payload.session_id)

            compiled_graph = graph_cache[payload.session_id]

            # Invoke the graph — MemorySaver keyed by thread_id = session_id
            config = {"configurable": {"thread_id": payload.session_id}}
            result = await compiled_graph.ainvoke(
                {
                    "messages": [HumanMessage(content=payload.message)],
                    "patient_id": payload.patient_id,
                    "tools_used": [],
                },
                config=config,
            )

            # Extract the final AI reply
            final_message = result["messages"][-1]
            reply = (
                final_message.content
                if hasattr(final_message, "content")
                else str(final_message)
            )

            # Collect unique tool names called during this turn
            for msg in result["messages"]:
                for tc in getattr(msg, "tool_calls", []):
                    name = (
                        tc.get("name")
                        if isinstance(tc, dict)
                        else getattr(tc, "name", None)
                    )
                    if name and name not in tools_used:
                        tools_used.append(name)

            return ChatResponse(
                reply=reply,
                patient_id=payload.patient_id,
                session_id=payload.session_id,
                tools_used=tools_used if tools_used else None,
            )

    except Exception as exc:
        if _dependency_unavailable(exc):
            logger.warning("Chat dependency unavailable")
            raise HTTPException(status_code=503, detail="Chat unavailable") from None
        logger.error("Chat processing failed")
        raise HTTPException(status_code=500, detail="Chat processing failed") from None


@router.delete("/{session_id}", status_code=204)
async def clear_session(session_id: str, request: Request):
    """
    Clear the conversation history for a session.

    Removes the compiled LangGraph from the cache, which resets the
    MemorySaver checkpointer and erases all conversation history.
    This operation is idempotent — returns 204 whether or not the session existed.
    """
    graph_cache: dict = request.app.state.chatbot_graphs
    if session_id in graph_cache:
        del graph_cache[session_id]
        _active_sessions.discard(session_id)
        logger.info("Chat session cleared")


@router.get("/sessions")
async def list_active_sessions():
    """List all currently active chat session IDs."""
    return {"active_sessions": list(_active_sessions), "count": len(_active_sessions)}
