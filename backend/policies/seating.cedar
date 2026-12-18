// Shaadi Seating Solver — AWS Cedar Authorization Policies
// Governs LeadPlanner, FamilyHost, and VenueUsher across tent operations.

@id("permit-lead-planner-all")
permit(
    principal == Role::"LeadPlanner",
    action in [
        Action::"solve_layout",
        Action::"repair_rsvp",
        Action::"toggle_heater",
        Action::"unlock_elder_table"
    ],
    resource == Floorplan::"wedding-tent"
);

@id("permit-family-host-rsvp")
permit(
    principal == Role::"FamilyHost",
    action == Action::"repair_rsvp",
    resource == Floorplan::"wedding-tent"
);

@id("forbid-family-host-toggle-heater")
forbid(
    principal == Role::"FamilyHost",
    action == Action::"toggle_heater",
    resource == Floorplan::"wedding-tent"
);

@id("forbid-family-host-full-solve")
forbid(
    principal == Role::"FamilyHost",
    action == Action::"solve_layout",
    resource == Floorplan::"wedding-tent"
);

@id("forbid-family-host-unlock-elder")
forbid(
    principal == Role::"FamilyHost",
    action == Action::"unlock_elder_table",
    resource == Floorplan::"wedding-tent"
);

@id("forbid-venue-usher-mutations")
forbid(
    principal == Role::"VenueUsher",
    action in [
        Action::"solve_layout",
        Action::"repair_rsvp",
        Action::"toggle_heater",
        Action::"unlock_elder_table"
    ],
    resource == Floorplan::"wedding-tent"
);
