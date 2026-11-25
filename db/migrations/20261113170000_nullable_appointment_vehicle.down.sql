UPDATE appointments AS appointment
SET vehicle_id = (
    SELECT vehicle.vehicle_id
    FROM vehicles AS vehicle
    WHERE vehicle.customer_id = appointment.customer_id
    ORDER BY vehicle.vehicle_id
    LIMIT 1
)
WHERE appointment.vehicle_id IS NULL;

ALTER TABLE appointments ALTER COLUMN vehicle_id SET NOT NULL;
