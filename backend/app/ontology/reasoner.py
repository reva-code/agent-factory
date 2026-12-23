"""OWL reasoning over the Agent Factory ontology.

The TBox (agent_factory.ttl, plus learned.ttl for classes the Super Agent added) is combined with an ABox built from
the Agent Repository: one individual per agent, with its skills, runtime, success rate and the capability classes it
was given. A Java reasoner (HermiT by default, or Pellet) then infers:

- what every agent provides, including capabilities that follow from its skills (the hasSkill o enables property
  chain) and every broader capability (subclass reasoning);
- which defined classes each agent falls into (Translator, ToolUsingAgent, FoodSpecialist, ...);
- whether the whole thing is consistent (for example, no capability class sits under two disjoint domains).

Each agent also gets a closure axiom ("provides only <its capabilities>"). OWL is open-world: without it the reasoner
can never conclude that an agent does *not* do something, so universal restrictions like FoodSpecialist would never
hold.

To learn which agents provide capability C, the reasoner gets one query class per capability,
Q_C = Agent and (provides some C), and reports each agent's memberships.
"""

import asyncio
import hashlib
import io
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from rdflib import BNode, Graph, Literal, Namespace
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS, XSD

from app.config import config
from app.schemas import AgentOut

AF = Namespace("https://agent-factory.local/ontology#")
Q = Namespace("https://agent-factory.local/query#")
TBOX = Path(__file__).with_name("agent_factory.ttl")


def learned_path() -> Path:
    return config.data_dir / "ontology" / "learned.ttl"


@dataclass
class CapabilityClass:
    name: str
    label: str
    comment: str
    parents: list[str]  # direct, asserted


@dataclass
class AgentFacts:
    agent_id: str
    name: str
    direct: dict[str, str]  # capability -> "asserted" | "skill:<id>"
    provides: set[str]  # everything the reasoner infers the agent provides (upward closed)
    types: list[str]  # defined classes the agent was classified into
    unknown: list[str] = field(default_factory=list)  # asserted classes the ontology doesn't define


@dataclass
class Reasoning:
    consistent: bool
    error: str | None
    reasoner: str
    ms: int
    classes: dict[str, CapabilityClass]
    ancestors: dict[str, set[str]]  # capability -> its broader capabilities (inferred, excluding itself)
    agents: dict[str, AgentFacts]
    defined: dict[str, str]  # defined agent class -> label


def _tbox() -> Graph:
    g = Graph()
    g.bind("", AF)
    g.parse(TBOX, format="turtle")
    if learned_path().exists():
        g.parse(learned_path(), format="turtle")
    return g


def capability_classes(g: Graph | None = None) -> dict[str, CapabilityClass]:
    g = g if g is not None else _tbox()
    out = {}
    for c in g.transitive_subjects(RDFS.subClassOf, AF.Capability):
        if c == AF.Capability or not str(c).startswith(str(AF)):
            continue
        name = str(c)[len(str(AF)):]
        out[name] = CapabilityClass(
            name=name,
            label=str(g.value(c, RDFS.label) or name),
            comment=str(g.value(c, RDFS.comment) or ""),
            parents=[str(p)[len(str(AF)):] for p in g.objects(c, RDFS.subClassOf) if str(p).startswith(str(AF))],
        )
    return out


def _skill_enables(g: Graph) -> dict[str, list[str]]:
    """skill id -> capability classes it enables (from `skill a [owl:onProperty :enables; owl:someValuesFrom C]`)."""
    out: dict[str, list[str]] = {}
    for skill, r in g.subject_objects(RDF.type):
        if isinstance(r, BNode) and (r, OWL.onProperty, AF.enables) in g:
            c = g.value(r, OWL.someValuesFrom)
            if c is not None:
                out.setdefault(str(skill)[len(str(AF)):], []).append(str(c)[len(str(AF)):])
    return out


def _restriction(g: Graph, prop, kind, value) -> BNode:
    r = BNode()
    g.add((r, RDF.type, OWL.Restriction))
    g.add((r, OWL.onProperty, prop))
    g.add((r, kind, value))
    return r


def _class_expr(g: Graph, kind, members: list) -> BNode:
    node, items = BNode(), BNode()
    Collection(g, items, members)
    g.add((node, RDF.type, OWL.Class))
    g.add((node, kind, items))
    return node


def build_graph(agents: list[AgentOut], tool_skills: set[str], queries: bool = True) -> tuple[Graph, dict]:
    """TBox + ABox (+ query classes). Returns the graph and per-agent direct capabilities."""
    g = _tbox()
    classes = capability_classes(g)
    enables = _skill_enables(g)
    direct: dict[str, dict[str, str]] = {}
    unknown: dict[str, list[str]] = {}
    for a in agents:
        ind = AF[a.id]
        g.add((ind, RDF.type, OWL.NamedIndividual))
        g.add((ind, RDF.type, AF.Agent))
        g.add((ind, RDFS.label, Literal(a.name)))
        g.add((ind, AF.runsOn, AF.AX if a.runtime == "ax" else AF.Local))
        if a.success_rate is not None:
            g.add((ind, AF.successRate, Literal(Decimal(f"{a.success_rate:.3f}"), datatype=XSD.decimal)))
        caps: dict[str, str] = {}
        for s in a.skills:
            sk = AF[s.skill_id]
            g.add((ind, AF.hasSkill, sk))
            if (sk, RDF.type, AF.Skill) not in g and (sk, RDF.type, AF.ToolSkill) not in g:
                g.add((sk, RDF.type, OWL.NamedIndividual))
                g.add((sk, RDF.type, AF.ToolSkill if s.skill_id in tool_skills else AF.Skill))
            for c in enables.get(s.skill_id, []):
                caps.setdefault(c, f"skill:{s.skill_id}")
        for c in a.capability_classes:
            if c in classes:
                caps[c] = "asserted"
                g.add((ind, RDF.type, _restriction(g, AF.provides, OWL.someValuesFrom, AF[c])))
            else:
                unknown.setdefault(a.id, []).append(c)
        # Closure: the agent provides only these (closed-world for this agent).
        only = _class_expr(g, OWL.unionOf, [AF[c] for c in caps]) if caps else OWL.Nothing
        g.add((ind, RDF.type, _restriction(g, AF.provides, OWL.allValuesFrom, only)))
        direct[a.id] = caps
    if len(agents) > 1:
        diff = BNode()
        g.add((diff, RDF.type, OWL.AllDifferent))
        lst = BNode()
        Collection(g, lst, [AF[a.id] for a in agents])
        g.add((diff, OWL.distinctMembers, lst))
    if queries:
        for c in classes:
            q = Q[f"Q_{c}"]
            g.add((q, RDF.type, OWL.Class))
            g.add((q, OWL.equivalentClass,
                   _class_expr(g, OWL.intersectionOf, [AF.Agent, _restriction(g, AF.provides, OWL.someValuesFrom, AF[c])])))  # fmt: skip
    return g, {"direct": direct, "unknown": unknown, "classes": classes}


def _defined_agent_classes(g: Graph) -> dict[str, str]:
    out = {}
    for s in g.subjects(OWL.equivalentClass, None):
        if str(s).startswith(str(AF)) and s != AF.Runtime:
            out[str(s)[len(str(AF)):]] = str(g.value(s, RDFS.label) or s)
    return out


def _run(agents: list[AgentOut], tool_skills: set[str]) -> Reasoning:
    import owlready2

    g, built = build_graph(agents, tool_skills)
    classes, defined = built["classes"], _defined_agent_classes(g)
    owlready2.JAVA_EXE = config.java_bin
    world = owlready2.World()
    world.get_ontology("https://agent-factory.local/run").load(
        fileobj=io.BytesIO(g.serialize(format="nt", encoding="utf-8")), format="ntriples")  # fmt: skip
    t0 = time.monotonic()
    reasoner = config.ontology_reasoner
    try:
        if reasoner == "pellet":
            owlready2.sync_reasoner_pellet(world, infer_property_values=False, debug=0)
        else:
            owlready2.sync_reasoner_hermit(world, infer_property_values=False, debug=0)
    except owlready2.OwlReadyInconsistentOntologyError as e:
        return Reasoning(False, f"The ontology is inconsistent: {e}"[:500], reasoner, int((time.monotonic() - t0) * 1000),
                         classes, {}, {}, defined)  # fmt: skip
    ms = int((time.monotonic() - t0) * 1000)

    def names(entity, ns) -> set[str]:
        return {c.iri[len(str(ns)):] for c in entity.ancestors() if c.iri.startswith(str(ns))}

    ancestors = {c: names(world[str(AF[c])], AF) - {c, "Capability"} for c in classes}
    facts = {}
    for a in agents:
        ind = world[str(AF[a.id])]
        types: set = set()
        for t in ind.is_a:
            if isinstance(t, owlready2.ThingClass):
                types |= set(t.ancestors())
        provides = {t.iri[len(str(Q)) + 2:] for t in types if t.iri.startswith(str(Q))}
        facts[a.id] = AgentFacts(
            agent_id=a.id, name=a.name, direct=built["direct"][a.id], provides=provides,
            types=sorted(t.iri[len(str(AF)):] for t in types if t.iri[len(str(AF)):] in defined),
            unknown=built["unknown"].get(a.id, []),
        )  # fmt: skip
    return Reasoning(True, None, reasoner, ms, classes, ancestors, facts, defined)


class OntologyService:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._cache: tuple[str, Reasoning] | None = None

    async def reason(self, agents: list[AgentOut], tool_skills: set[str]) -> Reasoning:
        """Cached until the ontology files or anything the ABox is built from changes."""
        key = hashlib.sha256(TBOX.read_bytes() + (learned_path().read_bytes() if learned_path().exists() else b"")
                             + repr(sorted((a.id, a.name, a.runtime, a.success_rate, tuple(a.capability_classes),
                                            tuple(s.skill_id for s in a.skills)) for a in agents)).encode()
                             + repr(sorted(tool_skills)).encode()).hexdigest()  # fmt: skip
        async with self._lock:
            if self._cache and self._cache[0] == key:
                return self._cache[1]
            result = await asyncio.to_thread(_run, agents, tool_skills)
            self._cache = (key, result)
            return result

    def invalidate(self) -> None:
        self._cache = None


ontology = OntologyService()


def qualified(r: Reasoning, required: list[str]) -> list[dict[str, Any]]:
    """Agents that can do a subtask needing `required` capability classes, best relation first.

    exact     the agent provides exactly that class
    narrower  it provides a more specific kind (a Localization agent for Translation)
    broader   it provides a more general kind that includes it (a WebResearch agent for MarketResearch)
    """
    order = {"exact": 0, "narrower": 1, "broader": 2}
    out = []
    for a in r.agents.values():
        matches = []
        for c in required:
            if c not in r.classes:
                continue
            if c in a.direct:
                matches.append({"required": c, "provided": c, "relation": "exact", "via": a.direct[c]})
            elif c in a.provides:
                below = sorted(d for d in a.direct if c in r.ancestors.get(d, set()))
                matches.append({"required": c, "provided": below[0] if below else c, "relation": "narrower",
                                "via": a.direct.get(below[0], "inferred") if below else "inferred"})  # fmt: skip
            else:
                above = sorted(d for d in a.direct if d in r.ancestors.get(c, set()))
                if above:
                    matches.append({"required": c, "provided": above[0], "relation": "broader", "via": a.direct[above[0]]})
        if matches:
            out.append({"agent_id": a.agent_id, "name": a.name, "matches": matches, "covers": len(matches),
                        "best": min(order[m["relation"]] for m in matches)})  # fmt: skip
    out.sort(key=lambda x: (-x["covers"], x["best"], x["name"]))
    return out


def taxonomy_text(classes: dict[str, CapabilityClass] | None = None) -> str:
    """Indented class tree for prompts."""
    classes = classes or capability_classes()
    children: dict[str, list[str]] = {}
    for c in classes.values():
        for p in c.parents or ["Capability"]:
            children.setdefault(p, []).append(c.name)
    lines: list[str] = []

    def walk(name: str, depth: int) -> None:
        for ch in sorted(children.get(name, []), key=lambda n: classes[n].label):
            k = classes[ch]
            lines.append(f"{'  ' * depth}- {k.name}: {k.label}{' - ' + k.comment if k.comment else ''}")
            walk(ch, depth + 1)

    walk("Capability", 0)
    return "\n".join(lines)


_NAME = re.compile(r"^[A-Z][A-Za-z0-9]{2,60}$")


def add_learned_class(name: str, parent: str, label: str = "", comment: str = "") -> str | None:
    """Add a capability class the Super Agent introduced. Returns the class name, or None if rejected."""
    name = re.sub(r"[^A-Za-z0-9]", "", name.title() if " " in name else name)
    classes = capability_classes()
    if name in classes:
        return name
    if not _NAME.match(name) or parent not in classes:
        return None
    path = learned_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    g = Graph()
    g.bind("", AF)
    g.bind("owl", OWL)
    if path.exists():
        g.parse(path, format="turtle")
    c = AF[name]
    g.add((c, RDF.type, OWL.Class))
    g.add((c, RDFS.subClassOf, AF[parent]))
    g.add((c, RDFS.label, Literal(label or name)))
    if comment:
        g.add((c, RDFS.comment, Literal(comment)))
    g.add((c, RDFS.comment, Literal("Added by the Super Agent when designing an agent.")))
    path.write_text("# Capability classes the Super Agent added. Imports nothing: load it together with agent_factory.ttl.\n"
                    + g.serialize(format="turtle"))  # fmt: skip
    ontology.invalidate()
    return name


def export(agents: list[AgentOut], tool_skills: set[str], fmt: str = "turtle") -> str:
    """TBox + learned classes + the repository's agents, for Protégé (no query classes)."""
    g, _ = build_graph(agents, tool_skills, queries=False)
    return g.serialize(format="xml" if fmt == "rdfxml" else "turtle")


def explain(r: Reasoning, required: list[str]) -> dict[str, Any]:
    """Why each agent is or isn't on the shortlist for `required`, plus the slice of the class hierarchy that connects
    them (the required classes, every agent's capabilities, and their ancestors up to the top-level domain).
    Stored with the decision so the task view can draw the reasoning as it was at matching time."""
    known = [c for c in required if c in r.classes]
    shortlist = {q["agent_id"]: q["matches"] for q in qualified(r, known)}

    def domain(c: str) -> str:
        if r.classes[c].parents == ["Capability"]:
            return c
        return next((a for a in r.ancestors.get(c, set()) if r.classes[a].parents == ["Capability"]), c)

    def label(c: str) -> str:
        return r.classes[c].label if c in r.classes else c

    used: set[str] = set(known)
    agents = []
    for a in r.agents.values():
        caps = {c: via for c, via in a.direct.items() if c in r.classes}
        used |= set(caps)
        if a.agent_id in shortlist:
            agents.append({"agent_id": a.agent_id, "name": a.name, "caps": caps, "status": "qualified",
                           "matches": shortlist[a.agent_id], "types": a.types})  # fmt: skip
            continue
        if not caps:
            reason = "provides no capability (none set on the agent, and its skills enable none)"
        elif not known:
            reason = "the subtask's classes are not in the ontology"
        else:
            need = known[0]
            same = sorted(c for c in caps if domain(c) == domain(need))
            if not same:
                theirs = sorted({label(domain(c)) for c in caps})
                reason = (f"works in {', '.join(theirs)}, which is disjoint from {label(domain(need))} "
                          f"(top-level domains are owl:AllDisjointClasses)")  # fmt: skip
            else:
                reason = (f"same domain ({label(domain(need))}), but {', '.join(label(c) for c in same)} and "
                          f"{label(need)} are unrelated kinds: neither is a subclass of the other")  # fmt: skip
        agents.append({"agent_id": a.agent_id, "name": a.name, "caps": caps, "status": "excluded", "reason": reason,
                       "types": a.types})  # fmt: skip
    for c in list(used):
        used |= r.ancestors.get(c, set())
    classes = {}
    for c in used:
        if c not in r.classes:
            continue
        parents = [p for p in r.classes[c].parents if p != "Capability" and p in r.classes]
        classes[c] = {"label": r.classes[c].label, "parent": parents[0] if parents else None, "domain": domain(c)}
    disjoint = sorted({classes[c]["domain"] for c in classes} - {domain(c) for c in known})
    return {"required": known, "classes": classes, "agents": agents, "disjoint_domains": disjoint}
