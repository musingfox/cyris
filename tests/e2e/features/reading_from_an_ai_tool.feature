Feature: Reading an issue from an AI tool
  A reader connects an AI tool to their digest, and ends its access when they choose.

  Scenario: A disconnected AI tool reads nothing more
    Given a reader with an issue
    And an AI tool they connected to their digest
    When the tool asks for the latest issue
    Then it gets their latest issue and its link
    When they disconnect all AI tools
    Then the tool can read nothing of theirs
