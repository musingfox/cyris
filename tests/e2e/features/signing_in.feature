Feature: Signing in
  A reader signs in with a link mailed to their address, and the sign-in page tells nobody whose
  address is a reader's.

  Scenario: A reader who signed out signs in again with a mailed link
    Given a reader with an issue
    When they sign out
    Then their issue asks them to sign in
    When they ask there for a sign-in link and open it
    Then it takes them back to their issue

  Scenario: Someone new asks for a link when every place is taken
    Given a reader with no sources
    And every place in the beta is taken
    When someone new opens the sign-in page
    Then it says a new address cannot sign up, and links the waitlist
    When they and the reader each ask for a sign-in link
    Then both are told the same, that a link comes if the address can sign in
    And only the reader is mailed a link, which still signs them in
