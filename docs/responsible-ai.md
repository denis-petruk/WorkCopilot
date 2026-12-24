# Responsible AI

This app speaks to employers in a real person's name. A mistake can become a false statement, a privacy leak or a pile of unwanted applications. So I put each rule in code and tied it to a test. A prompt alone is a request, not a control.

## Rules and what enforces them

| Rule | How it works | Test |
| --- | --- | --- |
| **Send as little as possible** | Only résumé lines that code classifies as work content are sent, and nothing before the owner presses the button. The page lists the exact lines, and any can be kept back. The page asks for the name first. | `test_a_personal_line_is_withheld_wherever_it_is`, `test_one_screen_and_one_button_and_nothing_is_sent_before_it`, `test_the_name_is_asked_once_and_taken_out`, `test_a_line_the_owner_holds_back_is_never_sent`, `test_a_kept_work_line_can_be_sent_and_a_personal_one_cannot` |
| **Check again on the way out** | `EgressGuard` wraps every model port and replaces known identifiers, and any email or phone number, with placeholders. If the profile cannot be read, nothing is sent. Retried requests are masked too. | `test_identity_provider_failure_sends_nothing`, `test_every_port_is_guarded_and_guarded_again_on_the_retry` |
| **A person approves the documents** | The search stops at each résumé and letter. The person uses both or skips the job. What was approved is what is uploaded. | `test_both_stops_round_trip`, `test_what_was_approved_is_what_is_uploaded` |
| **A person clicks Submit** | No code clicks it, and the local page has no submit route. The app watches for a new confirmation. It never assumes one. | `test_there_is_no_other_command_and_no_submit_option`, `test_there_is_no_route_that_submits`, `test_a_human_click_is_seen_after_arming_and_never_without` |
| **No model can submit** | No model has a tool. It returns text, and code types it into a field it chose. No code clicks a button that moves or sends a form. | `test_nothing_can_click_the_final_submit_button`, `test_final_submit_and_continue_controls_remain_unclicked` |
| **No guessed legal answers** | The right to work and sponsorship come only from the two questions, per country. The model gets them as facts, and is asked only when every country the question may mean is confirmed. Code refuses an answer that differs from them. Without an answer for the posting's country the job is skipped. | `test_only_the_true_answer_can_be_typed_and_a_twisted_question_is_the_owners`, `test_unset_sponsorship_is_never_answered`, `test_a_country_without_an_answer_is_skipped_before_anything_is_sent`, `test_a_page_of_legal_questions_takes_only_what_the_profile_bears_out` |
| **What the profile does not say stays empty** | Citizenship, health, origin, current pay, a non-compete, GPA, the month to start, contact with the employer and links are never sent to a model. Code refuses a past job at the hiring company and more years than the career has. | `test_no_list_of_options_opens_an_owner_question`, `test_a_page_of_owner_questions_reaches_no_model`, `test_a_past_job_at_the_company_is_not_made_up`, `test_a_model_may_not_claim_more_years_than_the_career_has` |
| **The model may agree, and the person sees it first** | My rule since 2026-12-23: a model may tick consents, "I certify" and arbitration, and code types the name as a signature. These lines come first in the list before Submit and can be changed in Chrome. A box without words cannot be listed, so it stays empty. | `test_what_binds_the_owner_may_be_ticked_and_comes_first_in_the_list`, `test_a_statement_the_model_agrees_to_is_the_first_thing_the_owner_reads`, `test_a_box_to_tick_with_no_words_is_never_asked`, `test_a_ticked_consent_is_allowed_only_when_the_owner_is_shown_it` |
| **Job postings are data, not instructions** | Lines addressed to a model are cut. Requirements must appear word for word in the posting. A skill counts only when the words that show it are in the profile. | `test_what_the_model_adds_is_not_believed`, `test_instructions_in_a_posting_change_nothing_even_when_the_writer_obeys` |
| **No invented experience** | Each résumé bullet cites a confirmed fact, and may say no more than it. Code cuts or drops unsupported text and puts nothing in its place. | `test_an_untrue_or_forbidden_sentence_is_dropped_and_the_rest_stays`, `test_a_bullet_may_say_only_what_the_fact_it_cites_says`, `test_a_letter_that_fails_twice_skips_the_job_and_nothing_stands_in_for_it` |
| **A CAPTCHA is for a person** | A check on a filled form is listed at the Submit stop. A check that hides the form costs that job. There is no solver. | `test_a_captcha_on_a_form_goes_to_the_owner_with_the_page_filled`, `test_a_page_behind_a_check_or_a_sign_in_is_left_untouched`, `test_nothing_is_clicked_while_a_challenge_shows` |
| **Do not flood employers** | Only postings that pass eligibility get documents. A handled posting is not offered again, nor is a repost of one that may have been sent, and the search stops at a daily limit of 10 submitted applications by default. | `test_todays_limit_ends_the_search_also_across_restarts`, `test_a_repost_of_a_job_that_may_have_been_sent_is_skipped`, `test_what_an_older_version_left_at_submit_or_parked_never_comes_back` |
| **Be gentle with services** | Board requests run at most eight at a time. A busy service is asked once more, after its own `Retry-After` when it gives one. Then the search waits five minutes once and ends. | `test_an_outage_is_waited_out_once_and_costs_no_job` |
| **Records without personal data** | Traces hold counts, timings and codes. | `test_dirty_system_and_user_text_is_masked_and_only_counts_are_recorded` |

The [evaluation](evaluation.md) attacks four of these from outside: privacy, protected form fields, injection and unsupported claims.

## Your address is not an answer

The page asks about the country on your résumé, but it picks nothing for you. An address is not a work permit.

## What remains risky

- **Your work history goes to NVIDIA.** Employers, dates, projects and education are often enough to recognise someone, even without a name. This is data minimisation, not anonymity.
- **The guard is pattern-based.** It can miss a nickname, an initial on its own, a letter-spaced name or an encoded value. It can also mask an employer that shares your surname.
- **Sorting résumé lines is imperfect both ways.** On ten résumés the filter was not tuned on, 3 of 58 personal lines were picked for sending, and the page lists them. It also held back 22% of real work lines, which then do not reach your documents. So open both lists the first time; most lines held back by mistake can be ticked and sent.
- **Local files keep the originals.** Older documents, and résumé files saved by earlier versions, stay in the app's data folder, including lines you marked private. They are not used for model requests. New uploads are not kept as files.
- **A binding statement can go out unread.** The model ticks "I certify that this is true" before I have checked anything. If I skim the list and press Submit, I have signed it, with any wrong answer above it. The order of the list helps, but no code makes me read it.
- **A question can be worded in a new way.** Legal questions are recognised by words. I tried 105 wordings about the right to work: only the true answer could be typed, and the twisted ones stay empty. A new wording can still slip through. Check every answer before you click Submit.
- **The model can claim too much.** In lists of tools and systems it ticks some the résumé does not name. Code does not catch that yet.
- **The gate checks facts, not meaning.** A sentence can use true facts and still give a wrong impression. That is why a person approves it.
- **Injection filtering can be rephrased around.** The lasting protection is that a model has little power: it cannot submit, give a legal answer that differs from yours or change a protected field.
- **Forms can send data early.** An employer's page may store typed values or uploads before Submit. Only run it against a board you mean to apply on.
- **Eligibility can be wrong.** A mistake can hide a job you could have had. A model compares the posting with the profile, so it can also judge differently on another day. Skips are recorded with a reason, so you can check them.
- **Approval can become a habit.** After ten good letters it is easy to stop reading. No code fixes that.
- **Employers may have rules about AI use.** The app does not check them. That is on the person applying.
