"""Resolve the authorized inputs to one RDKit structure with an audit record."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Literal

try:
    from rdkit import Chem
    from rdkit.Chem import rdMolDescriptors, rdinchi
except (ImportError, OSError) as exc:
    _RDKIT_ERROR = str(exc)
else:
    _RDKIT_ERROR = None


Mode = Literal["daily", "autonomous", "fixed_layout"]
Source = Literal["inchi", "name"]
Status = Literal["resolved", "needs_review", "invalid_input", "environment_error", "generation_failed"]

_REQUEST_FIELDS = {
    "daily": {"mode", "sample_id", "inchi", "name", "formula"},
    "autonomous": {"mode", "sample_id", "inchi"},
    "fixed_layout": {"mode", "sample_id", "inchi", "layout"},
}
_INCHI = re.compile(r"InChI=1S?/[A-Za-z0-9,.;()+*?\-/]+")
_OPSIN_JAR = "opsin-cli-2.10.0-jar-with-dependencies.jar"
_OPSIN_PROMPT = "Run the jar using the -h flag for help. Enter a chemical name to begin:"
_IONIC_METALS = {3, 4, 11, 12, 19, 20, 37, 38, 55, 56, 87, 88}
_METALS = {*_IONIC_METALS, 13, *range(21, 32), *range(39, 51), *range(57, 84), *range(89, 117)}
_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉−", "0123456789-")
_FORMULA_TOKEN = re.compile(r"\[[1-9][0-9]*[A-Z][a-z]?\]|[A-Z][a-z]?|[1-9][0-9]*|[()\[\]]")


@dataclass(frozen=True)
class OpsinConfig:
    """Executable and JAR supplied by the caller for the offline name path."""

    jar: Path
    java: str | Path = "java"
    timeout_seconds: float = 30


@dataclass(frozen=True)
class ComponentIdentity:
    graph: str
    formula: str
    charge: int
    count: int


@dataclass(frozen=True)
class MoleculeIdentity:
    """Chemical graph and composition, independent of atom numbering and coordinates."""

    graph: str
    canonical_smiles: str
    formula: str
    element_counts: tuple[tuple[str, int], ...]
    total_charge: int
    components: tuple[ComponentIdentity, ...]
    metal_bonds: tuple[tuple[str, str, str, int], ...]

    def to_dict(self) -> dict:
        return {
            "graph": self.graph,
            "canonical_smiles": self.canonical_smiles,
            "formula": self.formula,
            "element_counts": dict(self.element_counts),
            "total_charge": self.total_charge,
            "components": [asdict(component) for component in self.components],
            "metal_bonds": [
                {"begin_element": begin, "end_element": end, "bond_type": kind, "count": count}
                for begin, end, kind, count in self.metal_bonds
            ],
        }


@dataclass(frozen=True)
class IdentityCheck:
    evidence: str
    status: str
    code: str
    message: str


@dataclass(frozen=True)
class IdentityResult:
    status: Status
    mode: Mode | None = None
    sample_id: str | None = None
    source: Source | None = None
    used_input: str | None = None
    mol: Chem.Mol | None = field(default=None, repr=False, compare=False)
    identity: MoleculeIdentity | None = None
    checks: tuple[IdentityCheck, ...] = ()
    fallback_reason: str | None = None
    code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "mode": self.mode,
            "sample_id": self.sample_id,
            "source": self.source,
            "used_input": self.used_input,
            "identity": self.identity.to_dict() if self.identity else None,
            "checks": [asdict(check) for check in self.checks],
            "fallback_reason": self.fallback_reason,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class _Request:
    mode: Mode
    sample_id: str | None
    inchi: str | None
    name: str | None
    formula: str | None


class _ResolutionError(Exception):
    def __init__(self, status: Status, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code

    def check(self, evidence: str) -> IdentityCheck:
        return IdentityCheck(evidence, self.status, self.code, str(self))


def _request_text(request: Mapping[str, object], key: str) -> str | None:
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _ResolutionError("invalid_input", "invalid_field_type", f"{key} must be a string.")
    return value.strip() or None


def _parse_request(request: Mapping[str, object]) -> _Request:
    if not isinstance(request, Mapping):
        raise _ResolutionError("invalid_input", "invalid_request", "The request must be a JSON object.")
    mode = request.get("mode", "daily")
    if not isinstance(mode, str) or mode not in _REQUEST_FIELDS:
        raise _ResolutionError("invalid_input", "invalid_mode", "Use daily, autonomous or fixed_layout mode.")
    unexpected = request.keys() - _REQUEST_FIELDS[mode]
    if unexpected:
        fields = ", ".join(sorted(map(str, unexpected)))
        raise _ResolutionError("invalid_input", "unexpected_fields", f"{mode} mode does not accept {fields}.")
    sample_id = _request_text(request, "sample_id")
    if sample_id is not None and not sample_id.isprintable():
        raise _ResolutionError("invalid_input", "invalid_sample_id", "sample_id must be a single printable identifier.")
    inchi = _request_text(request, "inchi")
    name = _request_text(request, "name")
    if not inchi and (mode != "daily" or not name):
        message = "A complete InChI or English name is required." if mode == "daily" else "A complete InChI is required."
        raise _ResolutionError("invalid_input", "missing_input", message)
    if mode == "fixed_layout" and not isinstance(request.get("layout"), Mapping):
        raise _ResolutionError("invalid_input", "missing_fixed_layout", "Fixed layout requires a layout object.")
    if name is not None and not name.isprintable():
        raise _ResolutionError("invalid_input", "invalid_name", "name must be a single printable English name.")
    return _Request(mode, sample_id, inchi, name, _request_text(request, "formula"))


def _formula_counts(formula: str) -> Counter[str]:
    text = "".join(formula.translate(_SUBSCRIPTS).split())
    # The optional formula checks elemental composition. Explicit isotope labels and
    # common charge suffixes do not contribute to the elemental counts.
    text = re.sub(r"(?:[⁰¹²³⁴⁵⁶⁷⁸⁹]*[⁺⁻]|\^[1-9][0-9]*[+-]|[+-][1-9][0-9]*|[+-])$", "", text)
    answer = Counter()
    for part in re.split(r"[.·]", text):
        coefficient_match = re.match(r"[1-9][0-9]*", part)
        coefficient = int(coefficient_match[0]) if coefficient_match else 1
        rest = part[coefficient_match.end():] if coefficient_match else part
        groups: list[tuple[str, Counter[str]]] = [("", Counter())]
        tokens = _FORMULA_TOKEN.findall(rest)
        if not tokens or "".join(tokens) != rest:
            raise ValueError("unrecognized formula tokens")
        i = 0
        while i < len(tokens):
            token = tokens[i]
            i += 1
            if token in ("(", "["):
                groups.append((")" if token == "(" else "]", Counter()))
                continue
            if token in (")", "]"):
                if len(groups) == 1 or groups[-1][0] != token or not groups[-1][1]:
                    raise ValueError("unbalanced formula group")
                _, unit = groups.pop()
            elif token[0].isdigit():
                raise ValueError("unexpected formula multiplier")
            else:
                symbol = token.lstrip("[0123456789").rstrip("]")
                unit = Counter({"H" if symbol in {"D", "T"} else symbol: 1})
            multiplier = 1
            if i < len(tokens) and tokens[i][0].isdigit():
                multiplier = int(tokens[i])
                i += 1
            groups[-1][1].update({symbol: amount * multiplier for symbol, amount in unit.items()})
        if len(groups) != 1:
            raise ValueError("unbalanced formula group")
        answer.update({symbol: amount * coefficient for symbol, amount in groups[0][1].items()})
    return answer


def _graph_signature(mol: Chem.Mol) -> str:
    fields = Chem.CXSmilesFields
    flags = (
        fields.CX_RADICALS | fields.CX_ENHANCEDSTEREO | fields.CX_BOND_ATROPISOMER
        | fields.CX_COORDINATE_BONDS | fields.CX_ZERO_BONDS
    )
    return Chem.MolToCXSmiles(mol, Chem.SmilesWriteParams(), flags)


def _metal_bonds(mol: Chem.Mol) -> tuple[tuple[str, str, str, int], ...]:
    contacts = Counter()
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtom(), bond.GetEndAtom()
        if begin.GetAtomicNum() not in _METALS and end.GetAtomicNum() not in _METALS:
            continue
        bond_type = str(bond.GetBondType())
        elements = (begin.GetSymbol(), end.GetSymbol())
        if not bond_type.startswith("DATIVE"):
            elements = tuple(sorted(elements))
        contacts[(*elements, bond_type)] += 1
    return tuple((*bond, count) for bond, count in sorted(contacts.items()))


def molecule_identity(mol: Chem.Mol) -> MoleculeIdentity:
    """Build an equality key that retains stereo, isotope, charge and metal bonds."""
    if _RDKIT_ERROR is not None:
        raise RuntimeError(f"RDKit could not load: {_RDKIT_ERROR}")
    normalized = Chem.Mol(mol)
    for atom in normalized.GetAtoms():
        atom.SetAtomMapNum(0)
    normalized = Chem.RemoveHs(normalized)
    composition = Counter(atom.GetSymbol() for atom in normalized.GetAtoms())
    composition["H"] += sum(atom.GetTotalNumHs() for atom in normalized.GetAtoms())
    components = Counter(
        (_graph_signature(frag), rdMolDescriptors.CalcMolFormula(frag), Chem.GetFormalCharge(frag))
        for frag in Chem.GetMolFrags(normalized, asMols=True, sanitizeFrags=False)
    )
    return MoleculeIdentity(
        graph=_graph_signature(normalized),
        canonical_smiles=Chem.MolToSmiles(normalized),
        formula=rdMolDescriptors.CalcMolFormula(normalized),
        element_counts=tuple(sorted((symbol, count) for symbol, count in composition.items() if count)),
        total_charge=Chem.GetFormalCharge(normalized),
        components=tuple(ComponentIdentity(*component, count) for component, count in sorted(components.items())),
        metal_bonds=_metal_bonds(mol),
    )


def _coordination_unresolved(mol: Chem.Mol) -> bool:
    fragments = Chem.GetMolFrags(mol)
    if len(fragments) < 2:
        return False
    metals = [
        frag for frag in fragments
        if len(frag) == 1 and mol.GetAtomWithIdx(frag[0]).GetAtomicNum() in _METALS
    ]
    others = [frag for frag in fragments if frag not in metals]
    if not metals or not others:
        return False
    # Recognize explicit simple ionic components while treating disconnected
    # metal/ligand encodings conservatively when InChI does not give their bonds.
    metal_atoms = [mol.GetAtomWithIdx(frag[0]) for frag in metals]
    simple_cations = all(atom.GetAtomicNum() in _IONIC_METALS for atom in metal_atoms)
    monatomic_anions = all(
        len(frag) == 1 and not mol.GetAtomWithIdx(frag[0]).GetTotalNumHs() for frag in others
    )
    explicit_ions = all(atom.GetFormalCharge() > 0 for atom in metal_atoms) and all(
        sum(mol.GetAtomWithIdx(index).GetFormalCharge() for index in frag) < 0 for frag in others
    )
    return not (explicit_ions and (simple_cations or monatomic_anions))


def _verified_graph(mol: Chem.Mol) -> MoleculeIdentity:
    if not mol.GetNumAtoms() or any(atom.GetAtomicNum() == 0 or atom.HasQuery() for atom in mol.GetAtoms()):
        raise _ResolutionError("needs_review", "non_specific_structure", "The input does not specify all atoms.")
    if _coordination_unresolved(mol):
        raise _ResolutionError(
            "needs_review", "coordination_unresolved", "The metal and potential ligands are disconnected. Supply evidence for their bonding."
        )
    unspecified = [
        site for site in Chem.FindPotentialStereo(mol)
        if site.specified != Chem.StereoSpecified.Specified
    ]
    if unspecified:
        raise _ResolutionError(
            "needs_review", "stereo_unspecified", f"The input leaves {len(unspecified)} potential stereochemical site(s) unspecified."
        )
    return molecule_identity(mol)


def _parse_inchi(value: str) -> tuple[Chem.Mol, str]:
    if not _INCHI.fullmatch(value):
        raise _ResolutionError("invalid_input", "invalid_inchi", "Supply a complete version 1 InChI string.")
    # The low-level API exposes mismatches even when it supplies a partial molecule.
    try:
        mol, code, message, _ = rdinchi.InchiToMol(value, True, True)
    except (RuntimeError, ValueError) as exc:
        mol, code, message = None, -1, str(exc)

    layers = value.split("/")[2:]
    reconnected = any(layer.startswith("r") for layer in layers)
    fixed_h = any(layer.startswith("f") for layer in layers)
    if mol is None or code not in (0, 1):
        raw, raw_code, _, _ = rdinchi.InchiToMol(value, False, False)
        if raw is not None and raw_code in (0, 1):
            code = "coordination_lost" if reconnected else "inchi_graph_unsupported"
            raise _ResolutionError("generation_failed", code, message.strip() or "RDKit could not sanitize the supplied InChI graph.")
        raise _ResolutionError("invalid_input", "invalid_inchi", message.strip() or "RDKit could not parse this InChI.")

    # RDKit can decode H2 as one H atom with an attached implicit hydrogen.
    hydrogens = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 1 and atom.GetTotalNumHs()]
    if hydrogens:
        mol = Chem.AddHs(mol, onlyOnAtoms=hydrogens)
    if any(layer in {"s2", "s3"} for layer in layers):
        raise _ResolutionError(
            "generation_failed", "inchi_stereo_unsupported", "RDKit's InChI reader does not retain the relative or racemic stereo designation."
        )
    if any(layer[:1] in {"b", "t"} and ("?" in layer or "u" in layer) for layer in layers):
        raise _ResolutionError("needs_review", "stereo_unspecified", "The InChI declares undefined stereochemistry.")
    options = " ".join(flag for flag, enabled in (("/FixedH", fixed_h), ("/RecMet", reconnected)) if enabled)
    regenerated, _, diagnostic, _, _ = rdinchi.MolToInchi(mol, options)
    # Standard and non-standard forms can encode identical layers. Compare all layer contents.
    given_layers = value.removesuffix("/").split("/", 1)[1]
    returned_layers = regenerated.partition("/")[2]
    if reconnected and (given_layers != returned_layers or not _metal_bonds(mol)):
        raise _ResolutionError(
            "generation_failed", "coordination_lost", "RDKit could not reproduce the supplied InChI metal-reconnection layer."
        )
    if given_layers != returned_layers:
        diagnostic = message.strip() or diagnostic.strip()
        if fixed_h or any(layer[:1] in {"b", "t", "i"} for layer in layers):
            raise _ResolutionError(
                "generation_failed", "inchi_layer_lost", diagnostic or "The decoded structure could not reproduce the supplied InChI layers."
            )
        if "mismatch" in message.lower():
            raise _ResolutionError("invalid_input", "invalid_inchi", message.strip())
        raise _ResolutionError(
            "needs_review", "inchi_roundtrip_mismatch", diagnostic or "The decoded structure gives a different InChI."
        )
    return mol, message.strip()


def _parse_name(name: str, opsin: OpsinConfig | None) -> tuple[Chem.Mol, str]:
    config = opsin or OpsinConfig(Path(sys.prefix) / "share" / "opsin" / _OPSIN_JAR)
    jar = Path(config.jar)
    if not jar.is_file():
        raise _ResolutionError("environment_error", "opsin_jar_missing", f"OPSIN JAR is missing at {jar}.")
    executable = Path(config.java)
    if executable.is_absolute():
        java = str(executable) if executable.is_file() else None
    else:
        java = shutil.which(str(config.java))
    if java is None:
        raise _ResolutionError("environment_error", "java_missing", "The configured Java executable is unavailable.")
    # The portable download uses the Maven distribution. Offline bundles
    # retain the standalone JAR and its original invocation.
    launch = (["-cp", str(jar.parent / "*"), "uk.ac.cam.ch.wwmm.opsin.Cli"]
              if jar.name == "opsin-cli-2.10.0.jar" else ["-jar", str(jar)])
    try:
        result = subprocess.run(
            [java, "-Dfile.encoding=UTF-8", *launch, "-o", "extendedsmi"],
            input=f"{name}\n", capture_output=True, encoding="utf-8", errors="replace",
            timeout=config.timeout_seconds, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise _ResolutionError("environment_error", "opsin_timeout", "OPSIN exceeded its processing timeout.") from exc
    except OSError as exc:
        raise _ResolutionError("environment_error", "opsin_unavailable", f"Could not start OPSIN: {exc}") from exc
    diagnostic = "\n".join(
        line for line in result.stderr.strip().splitlines() if line.strip() and line != _OPSIN_PROMPT
    ).strip()
    if result.returncode != 0:
        raise _ResolutionError("environment_error", "opsin_failed", diagnostic or f"OPSIN exited with code {result.returncode}.")
    smiles = result.stdout.strip()
    if not smiles or "\n" in smiles or "STEREOCHEMISTRY_IGNORED" in diagnostic or "NAME_IS_AMBIGUOUS" in diagnostic:
        raise _ResolutionError("needs_review", "name_unresolved", diagnostic or "OPSIN did not establish a single structure.")
    params = Chem.SmilesParserParams()
    params.parseName = False
    mol = Chem.MolFromSmiles(smiles, params)
    if mol is None:
        raise _ResolutionError("generation_failed", "opsin_graph_unsupported", "RDKit could not read the structure returned by OPSIN.")
    return mol, diagnostic


def resolve_identity(request: Mapping[str, object], *, opsin: OpsinConfig | None = None) -> IdentityResult:
    """Validate the mode, resolve the graph and verify each supplied item of evidence."""
    try:
        parsed = _parse_request(request)
    except _ResolutionError as error:
        return IdentityResult(error.status, code=error.code, message=str(error), checks=(error.check("request"),))

    outcome = IdentityResult("resolved", mode=parsed.mode, sample_id=parsed.sample_id)
    if _RDKIT_ERROR is not None:
        error = _ResolutionError("environment_error", "rdkit_unavailable", f"RDKit could not load: {_RDKIT_ERROR}")
        return replace(outcome, status=error.status, code=error.code, message=str(error), checks=(error.check("rdkit"),))

    checks: list[IdentityCheck] = []
    source: Source | None = None
    mol = None
    identity = None
    evidence = "inchi"
    try:
        if parsed.inchi:
            try:
                mol, diagnostic = _parse_inchi(parsed.inchi)
            except _ResolutionError as error:
                if error.status != "invalid_input" or parsed.mode != "daily" or not parsed.name:
                    raise
                checks.append(error.check("inchi"))
                outcome = replace(outcome, fallback_reason=f"InChI could not be parsed: {error}")
            else:
                identity = _verified_graph(mol)
                checks.append(IdentityCheck("inchi", "passed", "inchi_verified", diagnostic or "The decoded graph reproduces the InChI layers."))
                source = "inchi"
        elif parsed.name:
            outcome = replace(outcome, fallback_reason="No InChI was supplied.")

        if parsed.name:
            evidence = "name"
            name_mol, diagnostic = _parse_name(parsed.name, opsin)
            name_identity = _verified_graph(name_mol)
            checks.append(IdentityCheck("name", "passed", "name_verified", diagnostic or "OPSIN supplied a structure that RDKit could represent."))
            if identity is not None:
                evidence = "inchi_name"
                if identity != name_identity:
                    raise _ResolutionError(
                        "needs_review", "identity_conflict",
                        f"InChI and name give different chemical graphs ({identity.graph} vs {name_identity.graph})."
                    )
                checks.append(IdentityCheck(evidence, "passed", "identity_match", "InChI and name give the same chemical graph."))
            else:
                source, mol, identity = "name", name_mol, name_identity

        if parsed.formula:
            evidence = "formula"
            try:
                supplied = _formula_counts(parsed.formula)
            except ValueError as exc:
                raise _ResolutionError("invalid_input", "invalid_formula", f"Could not read the formula: {exc}.") from exc
            if supplied != dict(identity.element_counts):
                raise _ResolutionError("needs_review", "formula_mismatch", f"The graph has formula {identity.formula}, unlike {parsed.formula}.")
            checks.append(IdentityCheck(evidence, "passed", "formula_match", "Element counts match the graph."))
    except _ResolutionError as error:
        return replace(outcome, status=error.status, code=error.code, message=str(error), checks=(*checks, error.check(evidence)))
    except (RuntimeError, ValueError) as error:
        failure = _ResolutionError("generation_failed", "identity_verification_failed", f"Could not verify the chemical graph: {error}")
        return replace(outcome, status=failure.status, code=failure.code, message=str(failure), checks=(*checks, failure.check(evidence)))

    return replace(
        outcome, source=source, used_input=parsed.inchi if source == "inchi" else parsed.name,
        mol=mol, identity=identity, checks=tuple(checks),
    )


def resolve_layout_fallback(
    request: Mapping[str, object], prior: IdentityResult, reason: str, *, opsin: OpsinConfig | None = None,
) -> IdentityResult:
    """Repeat identity checks for a daily name fallback after InChI layouts fail."""
    try:
        parsed = _parse_request(request)
    except _ResolutionError as error:
        return IdentityResult(error.status, code=error.code, message=str(error), checks=(error.check("request"),))
    layout_check = IdentityCheck("layout", "generation_failed", "inchi_layout_failed", reason)
    base = IdentityResult(
        "generation_failed", mode=parsed.mode, sample_id=parsed.sample_id, checks=(*prior.checks, layout_check),
        code=layout_check.code, message=reason,
    )
    if (
        parsed.mode != "daily" or prior.mode != parsed.mode or prior.status != "resolved"
        or prior.source != "inchi" or prior.used_input != parsed.inchi
        or prior.sample_id != parsed.sample_id or not parsed.name
    ):
        return base
    fallback = resolve_identity({key: value for key, value in request.items() if key != "inchi"}, opsin=opsin)
    checks = (*base.checks, *(replace(check, evidence=f"fallback_{check.evidence}") for check in fallback.checks))
    if fallback.status != "resolved":
        return replace(fallback, fallback_reason=reason, checks=checks)
    if fallback.identity != prior.identity:
        error = _ResolutionError("needs_review", "identity_conflict", "The fallback name graph differs from the verified InChI graph.")
        return replace(base, status=error.status, code=error.code, message=str(error), checks=(*checks, error.check("inchi_name")), fallback_reason=reason)
    return replace(fallback, fallback_reason=reason, checks=checks)
