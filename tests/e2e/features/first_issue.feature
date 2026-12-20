Feature: First issue
  A reader who adds a feed and starts the first issue reads that feed's articles in it.

  Scenario: A reader with no sources gets a first issue from the feed they add
    Given a reader with no sources
    When they add a feed with new articles
    And they start the first issue
    Then within <first issue limit> their first issue is ready
    And it shows the feed's new articles
