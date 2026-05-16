"""Controlled vocabularies — the closed sets that drive faceted retrieval.

Adding a value here is a schema change; do it deliberately.
Adding tags from outside this set silently is the kind of drift the auditor
graph catches.
"""

from __future__ import annotations
from enum import StrEnum


class Jurisdiction(StrEnum):
    EU = "EU"
    OECD = "OECD"
    CONST = "Constitucional"
    ESTADO = "Estado"
    CCAA = "CCAA"
    FORAL_PV = "Foral_PV"
    FORAL_NAV = "Foral_Nav"
    LOCAL = "Local"


class Branch(StrEnum):
    LEGISLATIVO = "Legislativo"
    EJECUTIVO = "Ejecutivo"
    JUDICIAL = "Judicial"
    ECON_ADMIN = "Economico_Administrativo"
    REGULADOR = "Regulador"
    DOCTRINAL = "Doctrinal"
    SEGURIDAD_SOCIAL = "Seguridad_Social"
    PARA_FISCAL = "Para_Fiscal"
    SOFT = "Soft"


class BindingForce(StrEnum):
    """Hierarchy of authority. Audit/closure checks reason over this."""
    PRIMARIA = "primaria"                      # Constitución, leyes orgánicas, leyes, RDL, RDLeg, EU primary
    REGLAMENTARIA = "reglamentaria"            # RD reglamentos, órdenes, ICAC resoluciones
    DOCTRINAL_VINCULANTE = "doctrinal_vinculante"  # DGT consulta vinculante, TEAC unif. criterio
    DOCTRINAL_PERSUASIVA = "doctrinal_persuasiva"  # DGT no vinculantes, TEAR, AEAT criterios
    JURISPRUDENCIAL = "jurisprudencial"        # TS, AN, TSJ, TC, TJUE
    SOFT = "soft"                              # AEAT manuales, INFORMA, AECA, OECD


class NormKind(StrEnum):
    """The :Norm sublabel applied in FalkorDB."""
    LEY = "Ley"
    LEY_ORGANICA = "LeyOrganica"
    RDL = "RDLey"
    RDLEG = "RDLeg"
    REGLAMENTO = "Reglamento"
    ORDEN = "Orden"
    RESOLUCION = "Resolucion"
    INSTRUCCION = "Instruccion"
    ARTICULO = "Articulo"
    APARTADO = "Apartado"
    CONSULTA = "Consulta"                # DGT
    RESOLUCION_EA = "ResolucionEA"       # TEAC/TEAR
    SENTENCIA = "Sentencia"              # TS/AN/TSJ/TC/TJUE
    MANUAL = "Manual"                    # AEAT manuales prácticos
    INFORMA_QA = "InformaQA"             # AEAT INFORMA
    PGC = "PGC"
    NIIF = "NIIF"
    NTA = "NTA"                          # Norma Técnica Auditoría
    NORMA_FORAL = "NormaForal"
    DIRECTIVA = "Directiva"
    REGLAMENTO_EU = "ReglamentoEU"
    DECISION_EU = "DecisionEU"
    CDI = "CDI"                          # Convenio doble imposición


class Tax(StrEnum):
    IRPF = "IRPF"
    IVA = "IVA"
    IS = "IS"
    RETA = "RETA"
    ITP_AJD = "ITP_AJD"
    ISD = "ISD"
    IIEE = "IIEE"
    IBI = "IBI"
    IAE = "IAE"
    IRNR = "IRNR"
    IP = "IP"
    PLUSVALIA = "Plusvalia"
    IVTM = "IVTM"
    ICIO = "ICIO"
    IGTE = "IGTE"
    IGIC = "IGIC"                        # Canarias
    IPSI = "IPSI"                        # Ceuta/Melilla
    AJUARES = "Ajuares"
    PROCEDIMIENTO = "Procedimiento"      # LGT-procedure, no specific tax


class Regime(StrEnum):
    ESTIM_DIRECTA = "estim_directa"
    ESTIM_DIRECTA_SIMPLIF = "estim_directa_simplif"
    ESTIM_OBJETIVA = "estim_objetiva"     # módulos
    SIMPLIFICADO_IVA = "simplificado_iva"
    RECARGO_EQUIV = "recargo_equivalencia"
    REAGP = "REAGP"                       # agricultura
    CRITERIO_CAJA = "criterio_caja"
    ROI = "ROI"                           # Operadores Intracomunitarios
    SII = "SII"                           # Suministro Inmediato Información
    REDEME = "REDEME"
    GRUPO_ENTIDADES = "grupo_entidades"
    REVA = "REVA"                         # bienes usados, arte, antigüedades
    ORO_INVERSION = "oro_inversion"
    AGENCIAS_VIAJES = "agencias_viajes"
    GRUPO_CONSOLIDACION_FISCAL = "consolidacion_fiscal"


class AccTopic(StrEnum):
    AMORTIZACIONES = "amortizaciones"
    PROVISIONES = "provisiones"
    DETERIOROS = "deterioros"
    INGRESOS = "ingresos"
    GASTOS = "gastos"
    INMOVILIZADO_MATERIAL = "inmovilizado_material"
    INMOVILIZADO_INTANGIBLE = "inmovilizado_intangible"
    INMOVILIZADO_INVERSIONES = "inmovilizado_inversiones"
    EXISTENCIAS = "existencias"
    PASIVO_FINANCIERO = "pasivo_financiero"
    PATRIMONIO_NETO = "patrimonio_neto"
    INSTRUMENTOS_FINANCIEROS = "instrumentos_financieros"
    COMBINACIONES_NEGOCIO = "combinaciones_negocio"
    CONSOLIDACION = "consolidacion"
    NIIF_ENDOSADAS = "niif_endosadas"
    MONEDA_EXTRANJERA = "moneda_extranjera"
    SUBVENCIONES = "subvenciones"
    OPERACIONES_VINCULADAS = "operaciones_vinculadas"
    ARRENDAMIENTOS = "arrendamientos"


class Entity(StrEnum):
    AUTONOMO = "autonomo"
    AUTONOMO_TRADE = "autonomo_TRADE"
    AUTONOMO_SOCIETARIO = "autonomo_societario"
    SOCIEDAD_CIVIL = "sociedad_civil"
    COMUNIDAD_BIENES = "comunidad_bienes"
    SLU = "SLU"
    SL = "SL"
    SA = "SA"
    PERSONA_FISICA = "persona_fisica"
    NO_RESIDENTE = "no_residente"
    COOPERATIVA = "cooperativa"
    FUNDACION = "fundacion"
    ASOCIACION = "asociacion"


class Phase(StrEnum):
    ALTA_CENSAL = "alta_censal"
    AUTOLIQUIDACION = "autoliquidacion"
    PAGO_FRACCIONADO = "pago_fraccionado"
    DECLARACION_INFORMATIVA = "declaracion_informativa"
    COMPROBACION = "comprobacion"
    INSPECCION = "inspeccion"
    SANCION = "sancion"
    RECAUDACION = "recaudacion"
    APREMIO = "apremio"
    DEVOLUCION = "devolucion"
    REVISION = "revision"
    SUSPENSION = "suspension"
    APLAZAMIENTO = "aplazamiento"


class LeverEffect(StrEnum):
    """How a lever changes the taxpayer's position. Drives ranking."""
    REDUCE_BASE = "reduce_base_imponible"
    DEFER = "defer"
    SHIFT_REGIME = "shift_regime"
    SPLIT_INCOME = "split_income"
    ACCELERATE_AMORT = "accelerate_amortization"
    OFFSET_LOSS = "offset_loss"
    TIMING = "timing"
    REGIME_CHOICE = "regime_choice"
    JURISDICTION_CHOICE = "jurisdiction_choice"   # foral vs común


class LeverMagnitude(StrEnum):
    MATERIAL = "material"      # >5% of base imponible typical case
    MODERATE = "moderate"      # 1-5%
    MARGINAL = "marginal"      # <1%


class LeverRisk(StrEnum):
    """Likelihood AEAT contests the position. Drives the defensive citation."""
    BAJO = "bajo"
    MEDIO = "medio"
    ALTO = "alto"


class LeverGroundingRole(StrEnum):
    """Why a norm grounds a lever — edge property on [:GROUNDED_IN]."""
    CREATES = "creates"        # the norm that establishes the lever
    DEVELOPS = "develops"      # reglamento that develops it
    LIMITS = "limits"          # imposes a cap or condition
    INTERPRETS = "interprets"  # interpretation of an existing rule


class FactSource(StrEnum):
    """Where a :TaxpayerFact came from. Determines refresh + trust."""
    HOLDED = "holded"
    MANUAL = "manual"
    BANK_FEED = "bank_feed"
    AEAT_EXTRACT = "aeat_extract"
    XERO = "xero"
    QUIPU = "quipu"
    CONTASIMPLE = "contasimple"
    SAGE = "sage"


class PaymentStatus(StrEnum):
    """Payment state of a Factura. Critical for criterio_caja simulation."""
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"
    OVERDUE = "overdue"
    WRITTEN_OFF = "written_off"


class IVATreatment(StrEnum):
    """How VAT on a fact is handled. Drives prorrata + recargo equivalencia logic."""
    FULLY_DEDUCTIBLE = "fully_deductible"
    PRORRATA_GENERAL = "prorrata_general"
    PRORRATA_ESPECIAL = "prorrata_especial"
    NON_DEDUCTIBLE = "non_deductible"
    REVERSE_CHARGE = "reverse_charge"          # ISP — autoliquidación
    EXEMPT = "exempt"
    EXPORT = "export"
    INTRACOMUNITARIO = "intracomunitario"
    EXENTO_LIMITADO = "exento_limitado"
    NOT_APPLICABLE = "not_applicable"          # e.g. recargo equivalencia


class CounterpartyRelationship(StrEnum):
    """Operaciones vinculadas — LIS art. 18 has different rules for related parties."""
    INDEPENDENT = "independent"
    RELATED_INDIVIDUAL = "related_individual"   # cónyuge, ascendiente, descendiente
    RELATED_ENTITY = "related_entity"            # 25%+ shareholding, common control
    GROUP = "group"                              # consolidación fiscal
    UNKNOWN = "unknown"


class AmortizationMethod(StrEnum):
    """How an asset is being amortized. Drives accelerate_amortization levers."""
    LINEAL = "lineal"
    DEGRESIVA_PORCENTAJE = "degresiva_porcentaje"
    DEGRESIVA_SUMA_DIGITOS = "degresiva_suma_digitos"
    LIBERTAD = "libertad_amortizacion"
    ACELERADA_PYMES = "acelerada_pymes"          # x2 lineal, art. 103 LIS
    ESPECIAL = "especial"                         # tabla específica


class LeverPrecondition(StrEnum):
    """Hint about what kind of precondition_fn this lever uses (for UI grouping)."""
    THRESHOLD = "threshold"                       # facturación-based
    REGIME_MATCH = "regime_match"
    FACT_PATTERN = "fact_pattern"                 # requires certain facts present
    TIMING = "timing"                             # deadline-bound
    ENTITY_TYPE = "entity_type"
    COMPOSITE = "composite"                       # multiple combined


class FactKind(StrEnum):
    """The :TaxpayerFact sublabel."""
    FACTURA_EMITIDA = "FacturaEmitida"
    FACTURA_RECIBIDA = "FacturaRecibida"
    GASTO = "Gasto"
    INGRESO = "Ingreso"
    ACTIVO = "Activo"
    PAGO = "Pago"
    OPERACION = "Operacion"
    EMPLEADO = "Empleado"
    VEHICULO = "Vehiculo"
    INMUEBLE = "Inmueble"


class PeriodKind(StrEnum):
    YEAR = "year"
    QUARTER = "quarter"
    MONTH = "month"


# Spanish tax form codes worth indexing as a closed set (extend as needed)
KNOWN_FORMS: frozenset[str] = frozenset({
    "036", "037", "030", "100", "102", "111", "115", "117", "123", "126",
    "130", "131", "180", "184", "190", "193", "200", "202", "210", "216",
    "220", "232", "303", "308", "309", "322", "347", "349", "353", "368",
    "390", "303", "390", "391", "410", "411", "560", "568", "576", "583",
    "584", "585", "586", "587", "588", "589", "590", "595", "596", "650",
    "651", "655", "714", "720", "721", "DD1", "DD2",
})
