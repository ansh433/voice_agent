from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from domain import (
    Appointment,
    AppointmentInterval,
    AppointmentStatus,
    AppointmentWriteOutcome,
    Branch,
    CancelAppointmentCommand,
    ConflictError,
    CreateAppointmentCommand,
    Customer,
    DefaultBusinessService,
    DomainError,
    ErrorCode,
    FixedClock,
    OpeningHours,
    PreferredLanguage,
    RescheduleAppointmentCommand,
    ServiceType,
    Vehicle,
    WriteDisposition,
)

pytestmark = pytest.mark.unit
INDIA = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 1, 15, 10, tzinfo=INDIA)


@dataclass
class FakeBusinessRepository:
    customer: Customer
    vehicle: Vehicle
    branch: Branch
    service: ServiceType
    appointments: dict[str, Appointment] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    ledger: dict[str, tuple[str, AppointmentWriteOutcome]] = field(default_factory=dict)
    next_appointment_number: int = 1

    async def lookup_customer_by_phone(self, phone: str) -> Customer | None:
        self.calls.append(f"lookup_customer:{phone}")
        return self.customer if phone == self.customer.phone else None

    async def list_branches(self, city: str | None = None) -> Sequence[Branch]:
        self.calls.append(f"list_branches:{city}")
        if city is None or city.casefold() == self.branch.city.casefold():
            return (self.branch,)
        return ()

    async def list_services(self, branch_id: str | None = None) -> Sequence[ServiceType]:
        self.calls.append(f"list_services:{branch_id}")
        if branch_id is None or branch_id == self.branch.branch_id:
            return (self.service,)
        return ()

    async def get_customer(self, customer_id: str) -> Customer | None:
        self.calls.append(f"get_customer:{customer_id}")
        return self.customer if customer_id == self.customer.customer_id else None

    async def list_customer_vehicles(self, customer_id: str) -> Sequence[Vehicle]:
        self.calls.append(f"list_customer_vehicles:{customer_id}")
        return (self.vehicle,) if customer_id == self.vehicle.customer_id else ()

    async def list_customer_appointments(self, customer_id: str) -> Sequence[Appointment]:
        self.calls.append(f"list_customer_appointments:{customer_id}")
        return tuple(
            item for item in self.appointments.values() if item.customer_id == customer_id
        )

    async def get_vehicle(self, vehicle_id: str) -> Vehicle | None:
        self.calls.append(f"get_vehicle:{vehicle_id}")
        return self.vehicle if vehicle_id == self.vehicle.vehicle_id else None

    async def get_branch(self, branch_id: str) -> Branch | None:
        self.calls.append(f"get_branch:{branch_id}")
        return self.branch if branch_id == self.branch.branch_id else None

    async def get_service(self, service_id: str) -> ServiceType | None:
        self.calls.append(f"get_service:{service_id}")
        return self.service if service_id == self.service.service_id else None

    async def get_appointment(self, appointment_id: str) -> Appointment | None:
        self.calls.append(f"get_appointment:{appointment_id}")
        return self.appointments.get(appointment_id)

    async def list_active_appointment_intervals(
        self,
        branch_id: str,
        service_id: str,
        window_start: datetime,
        window_end: datetime,
    ) -> Sequence[AppointmentInterval]:
        self.calls.append(f"list_intervals:{branch_id}:{service_id}")
        return tuple(
            AppointmentInterval(start_at=item.start_at, end_at=item.end_at)
            for item in self.appointments.values()
            if item.branch_id == branch_id
            and item.service_id == service_id
            and item.status in {AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED}
            and item.start_at < window_end
            and item.end_at > window_start
        )

    async def create_appointment(
        self,
        command: CreateAppointmentCommand,
        request_fingerprint: str,
    ) -> AppointmentWriteOutcome:
        self.calls.append("create_appointment")
        replay = self._replay(command.idempotency_key, request_fingerprint)
        if replay is not None:
            return replay

        end_at = command.start_at + timedelta(minutes=self.service.duration_minutes)
        self._require_slot_free(command.branch_id, command.service_id, command.start_at, end_at)
        appointment_id = f"appointment-{self.next_appointment_number}"
        self.next_appointment_number += 1
        appointment = Appointment(
            appointment_id=appointment_id,
            customer_id=command.customer_id,
            vehicle_id=command.vehicle_id,
            branch_id=command.branch_id,
            service_id=command.service_id,
            start_at=command.start_at,
            end_at=end_at,
            status=AppointmentStatus.CONFIRMED,
            idempotency_key=command.idempotency_key,
            version=1,
            created_at=NOW,
            updated_at=NOW,
        )
        self.appointments[appointment_id] = appointment
        outcome = AppointmentWriteOutcome(
            disposition=WriteDisposition.CREATED,
            appointment=appointment,
            request_fingerprint=request_fingerprint,
        )
        self.ledger[command.idempotency_key] = (request_fingerprint, outcome)
        return outcome

    async def reschedule_appointment(
        self,
        command: RescheduleAppointmentCommand,
        request_fingerprint: str,
    ) -> AppointmentWriteOutcome:
        self.calls.append("reschedule_appointment")
        replay = self._replay(command.idempotency_key, request_fingerprint)
        if replay is not None:
            return replay
        appointment = self._require_appointment(command.appointment_id)
        self._require_version(appointment, command.expected_version)
        if appointment.status not in {
            AppointmentStatus.SCHEDULED,
            AppointmentStatus.CONFIRMED,
        }:
            raise DomainError(
                ErrorCode.INVALID_APPOINTMENT_STATE,
                "appointment cannot be rescheduled",
            )
        end_at = command.new_start_at + timedelta(minutes=self.service.duration_minutes)
        self._require_slot_free(
            appointment.branch_id,
            appointment.service_id,
            command.new_start_at,
            end_at,
            exclude_id=appointment.appointment_id,
        )
        updated = appointment.model_copy(
            update={
                "start_at": command.new_start_at,
                "end_at": end_at,
                "version": appointment.version + 1,
                "updated_at": NOW + timedelta(minutes=1),
            }
        )
        self.appointments[appointment.appointment_id] = updated
        outcome = AppointmentWriteOutcome(
            disposition=WriteDisposition.RESCHEDULED,
            appointment=updated,
            request_fingerprint=request_fingerprint,
        )
        self.ledger[command.idempotency_key] = (request_fingerprint, outcome)
        return outcome

    async def cancel_appointment(
        self,
        command: CancelAppointmentCommand,
        request_fingerprint: str,
    ) -> AppointmentWriteOutcome:
        self.calls.append("cancel_appointment")
        replay = self._replay(command.idempotency_key, request_fingerprint)
        if replay is not None:
            return replay
        appointment = self._require_appointment(command.appointment_id)
        self._require_version(appointment, command.expected_version)
        if appointment.status is AppointmentStatus.CANCELLED:
            outcome = AppointmentWriteOutcome(
                disposition=WriteDisposition.ALREADY_CANCELLED,
                appointment=appointment,
                request_fingerprint=request_fingerprint,
            )
        elif appointment.status in {
            AppointmentStatus.SCHEDULED,
            AppointmentStatus.CONFIRMED,
        }:
            appointment = appointment.model_copy(
                update={
                    "status": AppointmentStatus.CANCELLED,
                    "version": appointment.version + 1,
                    "updated_at": NOW + timedelta(minutes=1),
                }
            )
            self.appointments[appointment.appointment_id] = appointment
            outcome = AppointmentWriteOutcome(
                disposition=WriteDisposition.CANCELLED,
                appointment=appointment,
                request_fingerprint=request_fingerprint,
            )
        else:
            raise DomainError(
                ErrorCode.INVALID_APPOINTMENT_STATE,
                "appointment cannot be cancelled",
            )
        self.ledger[command.idempotency_key] = (request_fingerprint, outcome)
        return outcome

    def _replay(
        self,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> AppointmentWriteOutcome | None:
        prior = self.ledger.get(idempotency_key)
        if prior is None:
            return None
        prior_fingerprint, prior_outcome = prior
        if prior_fingerprint != request_fingerprint:
            raise ConflictError(
                ErrorCode.IDEMPOTENCY_KEY_REUSED,
                "idempotency key was reused with a different request",
            )
        return prior_outcome

    def _require_appointment(self, appointment_id: str) -> Appointment:
        appointment = self.appointments.get(appointment_id)
        if appointment is None:
            raise DomainError(ErrorCode.APPOINTMENT_NOT_FOUND, "appointment was not found")
        return appointment

    def _require_version(self, appointment: Appointment, expected_version: int) -> None:
        if appointment.version != expected_version:
            raise ConflictError(ErrorCode.VERSION_CONFLICT, "appointment version changed")

    def _require_slot_free(
        self,
        branch_id: str,
        service_id: str,
        start_at: datetime,
        end_at: datetime,
        *,
        exclude_id: str | None = None,
    ) -> None:
        for existing in self.appointments.values():
            if (
                existing.appointment_id != exclude_id
                and existing.branch_id == branch_id
                and existing.service_id == service_id
                and existing.status in {AppointmentStatus.SCHEDULED, AppointmentStatus.CONFIRMED}
                and start_at < existing.end_at
                and end_at > existing.start_at
            ):
                raise ConflictError(ErrorCode.SLOT_CONFLICT, "appointment slot is unavailable")


@pytest.fixture
def repository() -> FakeBusinessRepository:
    customer = Customer(
        customer_id="customer-1",
        full_name="Asha Mehta",
        phone="+919876543210",
        preferred_language=PreferredLanguage.HINGLISH,
    )
    vehicle = Vehicle(
        vehicle_id="vehicle-1",
        customer_id=customer.customer_id,
        registration_number="MH02AB1234",
        make="Tata",
        model="Nexon",
        year=2024,
    )
    branch = Branch(
        branch_id="branch-1",
        name="MotorMitra Andheri",
        locality="Andheri East",
        city="Mumbai",
        timezone="Asia/Kolkata",
        opening_hours=tuple(
            OpeningHours(weekday=weekday, opens_at=time(9), closes_at=time(18))
            for weekday in range(7)
        ),
        supported_service_ids=("service-1",),
    )
    service = ServiceType(
        service_id="service-1",
        name="Periodic service",
        duration_minutes=60,
        description="Routine inspection and maintenance",
        base_price=Decimal("2499.00"),
    )
    existing = Appointment(
        appointment_id="appointment-existing",
        customer_id=customer.customer_id,
        vehicle_id=vehicle.vehicle_id,
        branch_id=branch.branch_id,
        service_id=service.service_id,
        start_at=datetime(2026, 1, 16, 10, tzinfo=INDIA),
        end_at=datetime(2026, 1, 16, 11, tzinfo=INDIA),
        status=AppointmentStatus.CONFIRMED,
        idempotency_key="existing-key",
        version=1,
        created_at=NOW - timedelta(days=1),
        updated_at=NOW - timedelta(days=1),
    )
    return FakeBusinessRepository(
        customer=customer,
        vehicle=vehicle,
        branch=branch,
        service=service,
        appointments={existing.appointment_id: existing},
    )


@pytest.fixture
def business_service(repository: FakeBusinessRepository) -> DefaultBusinessService:
    return DefaultBusinessService(repository, clock=FixedClock(NOW))


def create_command(
    *,
    start_at: datetime | None = None,
    confirmed: bool = True,
    idempotency_key: str = "create-key-1",
    customer_id: str = "customer-1",
) -> CreateAppointmentCommand:
    return CreateAppointmentCommand(
        customer_id=customer_id,
        vehicle_id="vehicle-1",
        branch_id="branch-1",
        service_id="service-1",
        start_at=start_at or datetime(2026, 1, 16, 12, tzinfo=INDIA),
        confirmed=confirmed,
        idempotency_key=idempotency_key,
    )


async def test_customer_lookup_success_and_failure(
    business_service: DefaultBusinessService,
) -> None:
    customer = await business_service.lookup_customer("+91 98765-43210")
    assert customer.customer_id == "customer-1"

    with pytest.raises(DomainError) as captured:
        await business_service.lookup_customer("+91 11111 11111")
    assert captured.value.code is ErrorCode.CUSTOMER_NOT_FOUND


async def test_customer_id_reads_are_scoped_to_the_customer(
    business_service: DefaultBusinessService,
) -> None:
    customer = await business_service.get_customer("customer-1")
    vehicles = await business_service.list_customer_vehicles("customer-1")
    appointments = await business_service.list_customer_appointments("customer-1")

    assert customer.customer_id == "customer-1"
    assert [vehicle.vehicle_id for vehicle in vehicles] == ["vehicle-1"]
    assert [appointment.appointment_id for appointment in appointments] == [
        "appointment-existing"
    ]


async def test_lists_branches_and_branch_services(
    business_service: DefaultBusinessService,
) -> None:
    branches = await business_service.list_branches(" Mumbai ")
    services = await business_service.list_services("branch-1")

    assert [branch.branch_id for branch in branches] == ["branch-1"]
    assert [service.service_id for service in services] == ["service-1"]


async def test_slot_availability_excludes_overlapping_candidates(
    business_service: DefaultBusinessService,
) -> None:
    availability = await business_service.check_available_slots(
        "branch-1",
        "service-1",
        date(2026, 1, 16),
    )

    starts = {slot.start_at.time() for slot in availability.slots}
    assert time(9) in starts
    assert time(10) not in starts
    assert time(11) in starts


async def test_create_requires_confirmation_before_any_repository_call(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    repository.calls.clear()

    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(create_command(confirmed=False))

    assert captured.value.code is ErrorCode.CONFIRMATION_REQUIRED
    assert repository.calls == []


async def test_create_rejects_non_future_time_before_any_repository_call(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    repository.calls.clear()

    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(create_command(start_at=NOW))

    assert captured.value.code is ErrorCode.START_TIME_NOT_FUTURE
    assert repository.calls == []


async def test_create_rejects_start_outside_slot_cadence_before_write(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(
            create_command(start_at=datetime(2026, 1, 16, 12, 15, tzinfo=INDIA))
        )

    assert captured.value.code is ErrorCode.INVALID_SLOT_CADENCE
    assert "create_appointment" not in repository.calls


async def test_create_happy_path_and_idempotent_replay(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    command = create_command()

    created = await business_service.create_appointment(command)
    replayed = await business_service.create_appointment(command)

    assert created.disposition is WriteDisposition.CREATED
    assert replayed.disposition is WriteDisposition.CREATED
    assert replayed.appointment == created.appointment
    assert len(repository.appointments) == 2


async def test_create_rejects_slot_conflict(
    business_service: DefaultBusinessService,
) -> None:
    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(
            create_command(start_at=datetime(2026, 1, 16, 10, 30, tzinfo=INDIA))
        )

    assert captured.value.code is ErrorCode.SLOT_CONFLICT


async def test_create_rejects_invalid_customer(
    business_service: DefaultBusinessService,
) -> None:
    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(create_command(customer_id="customer-missing"))

    assert captured.value.code is ErrorCode.CUSTOMER_NOT_FOUND


async def test_reschedule_happy_path_and_conflict(
    business_service: DefaultBusinessService,
) -> None:
    moved = await business_service.reschedule_appointment(
        RescheduleAppointmentCommand(
            appointment_id="appointment-existing",
            new_start_at=datetime(2026, 1, 16, 14, tzinfo=INDIA),
            expected_version=1,
            confirmed=True,
            idempotency_key="reschedule-key-1",
        )
    )
    assert moved.disposition is WriteDisposition.RESCHEDULED
    assert moved.appointment.version == 2

    await business_service.create_appointment(
        create_command(
            start_at=datetime(2026, 1, 17, 12, tzinfo=INDIA),
            idempotency_key="create-key-2",
        )
    )
    with pytest.raises(DomainError) as captured:
        await business_service.reschedule_appointment(
            RescheduleAppointmentCommand(
                appointment_id="appointment-existing",
                new_start_at=datetime(2026, 1, 17, 12, 30, tzinfo=INDIA),
                expected_version=2,
                confirmed=True,
                idempotency_key="reschedule-key-2",
            )
        )
    assert captured.value.code is ErrorCode.SLOT_CONFLICT


async def test_reschedule_rejects_seconds_outside_slot_cadence_before_write(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    with pytest.raises(DomainError) as captured:
        await business_service.reschedule_appointment(
            RescheduleAppointmentCommand(
                appointment_id="appointment-existing",
                new_start_at=datetime(2026, 1, 16, 14, 0, 1, tzinfo=INDIA),
                expected_version=1,
                confirmed=True,
                idempotency_key="reschedule-cadence-key",
            )
        )

    assert captured.value.code is ErrorCode.INVALID_SLOT_CADENCE
    assert "reschedule_appointment" not in repository.calls


async def test_cancel_and_cancel_already_cancelled(
    business_service: DefaultBusinessService,
) -> None:
    cancelled = await business_service.cancel_appointment(
        CancelAppointmentCommand(
            appointment_id="appointment-existing",
            expected_version=1,
            confirmed=True,
            idempotency_key="cancel-key-1",
        )
    )
    already_cancelled = await business_service.cancel_appointment(
        CancelAppointmentCommand(
            appointment_id="appointment-existing",
            expected_version=2,
            confirmed=True,
            idempotency_key="cancel-key-2",
        )
    )

    assert cancelled.disposition is WriteDisposition.CANCELLED
    assert already_cancelled.disposition is WriteDisposition.ALREADY_CANCELLED
    assert already_cancelled.appointment.version == 2


async def test_reusing_idempotency_key_with_new_payload_is_rejected(
    business_service: DefaultBusinessService,
) -> None:
    await business_service.create_appointment(create_command())

    with pytest.raises(DomainError) as captured:
        await business_service.create_appointment(
            create_command(
                start_at=datetime(2026, 1, 17, 13, tzinfo=INDIA),
            )
        )

    assert captured.value.code is ErrorCode.IDEMPOTENCY_KEY_REUSED


async def test_invalid_read_identifier_is_rejected_before_repository_call(
    business_service: DefaultBusinessService,
    repository: FakeBusinessRepository,
) -> None:
    repository.calls.clear()

    with pytest.raises(DomainError) as captured:
        await business_service.get_appointment("invalid id")

    assert captured.value.code is ErrorCode.INVALID_IDENTIFIER
    assert repository.calls == []
