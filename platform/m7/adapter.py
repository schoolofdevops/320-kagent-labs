"""Use the pinned kagent LangGraph runtime for the local reviewer."""
import json
from pathlib import Path

from reviewer import review


def review_text(text):
    return json.dumps(review(json.loads(text)), sort_keys=True)


def main():
    from kagent.core import KAgentConfig, materialize_from_bootstrap
    from kagent.langgraph import KAgentApp
    from langchain_core.messages import AIMessage
    from langgraph.graph import END, START, MessagesState, StateGraph

    def node(state):
        return {"messages": [AIMessage(content=review_text(state["messages"][-1].content))]}

    graph = StateGraph(MessagesState)
    graph.add_node("review", node)
    graph.add_edge(START, "review")
    graph.add_edge("review", END)
    materialize_from_bootstrap("/config")
    card = json.loads(Path("/config/agent-card.json").read_text())
    KAgentApp(graph=graph.compile(), agent_card=card,
              config=KAgentConfig.from_file(), tracing=False).build().run()


if __name__ == "__main__":
    main()
