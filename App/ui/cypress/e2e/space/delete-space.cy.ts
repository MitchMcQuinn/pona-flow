import { E2E_SPACE_DISPLAY_NAME, E2E_SPACE_ID } from "../../support/constants";

describe("space: workspace switcher", () => {
  it("shows the workspace name and can open another space", () => {
    cy.bootstrapApp();
    cy.get("#space-selector").should("be.visible").and("have.attr", "data-space-id", E2E_SPACE_ID);
    cy.get("#space-selector").click();
    cy.get('[data-testid="space-selector-menu"]').should("be.visible");
    cy.get('[data-testid="space-menu-item"]')
      .should("have.length", 1)
      .and("have.attr", "data-space-id", E2E_SPACE_ID)
      .and("contain", E2E_SPACE_DISPLAY_NAME);
    cy.get('[data-testid="space-selector-menu"] button').last().should("have.text", "create space");
    cy.get("#space-selector").click();
    cy.get('[data-testid="space-selector-menu"]').should("not.exist");

    cy.openSpaceSettings();
    cy.openSpaceTab("settings");
    cy.get('[data-testid="space-delete-btn"]').should("not.exist");
    cy.get('[data-testid="space-settings-save-btn"]').should("be.visible");
  });
});
