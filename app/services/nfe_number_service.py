from datetime import datetime
import re

from sqlalchemy import func

from app.auth import has_admin_tag
from app.models import Client, NfeDraft
from app.models.nfe_issuance import NfeIssuance

from app.extensions import db
from app.models.import_process import (
    NfeNumberSequence,
    NfeNumberSequenceStatusEnum,
)


class NfeSequenceRegressionError(ValueError):
    def __init__(self, *, requested: int, minimum: int):
        self.requested = requested
        self.minimum = minimum
        super().__init__(
            f"O número atual não pode regredir para {requested}. "
            f"O menor valor seguro é {minimum}."
        )


class NfeNumberSequenceService:
    def __init__(self, current_user):
        self.current_user = current_user

    @staticmethod
    def series_aliases(series):
        if not isinstance(series, str) or not re.fullmatch(r"[0-9]{1,3}", series):
            raise ValueError("Informe uma série com 1 a 3 dígitos.")
        value = str(int(series))
        return {value, value.zfill(2), value.zfill(3)}

    def _sequence(self, client_id, environment, model, series):
        aliases = self.series_aliases(series)
        # Lock an existing parent even on first use, before trying to insert a counter.
        owner = self.current_user.organization_id
        if not Client.query.filter_by(id=client_id, organization_id=owner).with_for_update().first():
            raise ValueError("Importador não encontrado.")
        rows = NfeNumberSequence.query.filter_by(
            organization_id=owner, client_id=client_id, environment=environment, model=model,
        ).filter(NfeNumberSequence.series.in_(aliases)).populate_existing().with_for_update().all()
        if len(rows) > 1:
            raise ValueError("Há mais de uma sequência para a mesma série fiscal. Concilie os contadores antes de reservar.")
        return rows[0] if rows else None

    def reserve_next_number(self, *, client_id, environment, model="55", series, requested=None):
        if requested is not None and (type(requested) is not int or not 1 <= requested <= 999999999):
            raise ValueError("Número dessa nota deve estar entre 1 e 999999999.")
        sequence = self._sequence(client_id, environment, model, series)
        owner = self.current_user.organization_id
        aliases = self.series_aliases(series)
        # Include archived drafts and issued documents (including legacy reservations).
        used = max(
            db.session.query(func.max(entity.number)).filter_by(
                organization_id=owner, importer_id=client_id, environment=environment, model=model,
            ).filter(entity.series.in_(aliases)).scalar() or 0
            for entity in (NfeDraft, NfeIssuance)
        )
        if sequence and sequence.status != NfeNumberSequenceStatusEnum.ACTIVE.value:
            raise ValueError("A sequência desta série está inativa.")
        minimum = max(used + 1, sequence.initial_number if sequence else 1,
                      (sequence.current_number or 0) + 1 if sequence else 1,
                      (sequence.last_reserved_number or 0) + 1 if sequence else 1)
        number = minimum if requested is None else requested
        if number < minimum:
            raise ValueError(f"Número indisponível nesta série. O próximo número livre na Click é {minimum}.")
        if number > (sequence.max_number if sequence else 999999999):
            raise ValueError("Sequência numérica da NF-e atingiu o número máximo permitido.")
        if not sequence and requested is None:
            raise ValueError("Sequência numérica da NF-e não configurada para este importador, ambiente, modelo e série.")
        if requested is not None and (not sequence or number > minimum) and not has_admin_tag(self.current_user):
            raise ValueError("Um administrador deve iniciar a série ou autorizar o avanço do contador.")
        now = datetime.now()
        if not sequence:
            sequence = NfeNumberSequence(organization_id=owner, client_id=client_id, model=model,
                environment=environment, series=str(int(series)), initial_number=number, max_number=999999999,
                status="active", created_by_user_id=self.current_user.id, created_at=now)
            db.session.add(sequence)
        sequence.current_number = sequence.last_reserved_number = number
        sequence.last_reserved_at = sequence.updated_at = now
        return number

    def create_or_update_nfe_number_sequence(
        self,
        *,
        client_id,
        environment: str,
        model: str,
        series: str,
        current_number: int | None = None,
        initial_number: int = 1,
        max_number: int = 999999999,
        status: str = "active",
    ) -> NfeNumberSequence:
        if environment != "production":
            raise ValueError(
                "Novas sequências fiscais aceitam somente o ambiente production."
            )
        if initial_number < 1:
            raise ValueError("Número inicial da sequência deve ser maior ou igual a 1.")
        if max_number > 999999999:
            raise ValueError("Número máximo da NF-e não pode ultrapassar 999999999.")
        if max_number < initial_number:
            raise ValueError("Número máximo não pode ser menor que o número inicial.")
        if current_number is not None and current_number < 0:
            raise ValueError("Número atual da sequência não pode ser negativo.")

        sequence = self._sequence(client_id, environment, model, series)
        now = datetime.now()
        is_new = sequence is None
        if is_new:
            sequence = NfeNumberSequence(
                organization_id=self.current_user.organization_id,
                client_id=client_id,
                environment=environment,
                model=model,
                series=series,
                created_by_user_id=self.current_user.id,
                created_at=now,
                updated_at=now,
            )
            db.session.add(sequence)

        persisted_current = 0 if is_new else int(sequence.current_number or 0)
        last_reserved = 0 if is_new else int(sequence.last_reserved_number or 0)
        minimum_safe = max(persisted_current, last_reserved, initial_number - 1)
        requested_current = minimum_safe if current_number is None else current_number
        if requested_current < minimum_safe:
            raise NfeSequenceRegressionError(
                requested=requested_current,
                minimum=minimum_safe,
            )
        if requested_current > max_number:
            raise ValueError(
                "Número atual não pode ser maior que o número máximo da sequência."
            )

        sequence.current_number = requested_current
        sequence.initial_number = initial_number
        sequence.max_number = max_number
        sequence.status = status
        sequence.updated_at = now
        return sequence
