Feature: Adding a source from an AI tool
  A reader asks their AI tool for a source, and reads it in their digest.

  Scenario: A feed the AI tool adds is in the next issue
    Given a reader with an issue
    And an AI tool they connected to their digest
    When the tool adds a feed with new articles
    Then the feed is among their sources
    When their next issue is made
    Then it shows the articles of the feed the tool added
