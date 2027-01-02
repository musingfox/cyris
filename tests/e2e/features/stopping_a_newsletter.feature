Feature: Stopping a newsletter
  A reader stops a newsletter from the issue that shows it, and reads no more of it.

  Scenario: A stopped sender's mail is in no later issue
    Given a reader whose issue shows a newsletter from a new sender
    When they stop that sender from the issue
    And the sender mails another newsletter
    And they add a feed with new articles
    And their next issue is made
    Then it shows the feed's articles, and not that mail
