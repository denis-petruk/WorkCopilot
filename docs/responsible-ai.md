# Responsible AI

This app speaks to employers in a real person's name. A mistake can become a false statement, a privacy leak or a pile of unwanted applications. So I put each rule in code and tied it to a test. A prompt alone is a request, not a control.

## Rules and what enforces them

| Rule | How it works | Test |
| --- | --- | --- |
| **Send as little as possible** | Only résumé lines that code classifies as work content are sent, and nothing before the owner presses the button. The page lists the exact lines, and any can be kept back. If the name is uncertain, the page asks for it first. | `test_a_personal_line_is_withheld_wherever_it_is`, `test_one_screen_and_one_button_and_nothing_is_sent_before_it`, `test_an_uncertain_name_is_the_third_question`, `test_a_line_the_owner_holds_back_is_never_sent`, `test_a_kept_work_line_can_be_sent_and_a_personal_one_cannot` |
| **Check again on the way out** | `EgressGuard` wraps every model port and replaces known identifiers, and any email or phone number, with placeholders. If the profile cannot be read, nothing is sent. Retried requests are masked too. | `test_identity_provider_failure_sends_nothing`, `test_every_port_is_guarded_and_guarded_again_on_the_retry` |
| **A person approves the documents** | The search stops at each résumé and letter. The person approves, asks for a rewrite, or skips the job. What was approved is what is uploaded. | `test_the_owner_can_ask_for_a_rewrite_a_few_times_and_skip`, `test_what_was_approved_is_what_is_uploaded` |
| **A person clicks Submit** | No code clicks it, and the local page has no submit route. The app watches for a new confirmation. It never assumes one. | `test_there_is_no_other_command_and_no_submit_option`, `test_there_is_no_route_that_submits`, `test_a_human_click_is_seen_after_arming_and_never_without` |
| **No model can submit** | No model has a tool. It returns text, and code types it into a field it chose. The click that turns a page refuses the final page and a sign-in page. | `test_nothing_can_click_the_final_submit_button`, `test_final_submit_and_continue_controls_remain_unclicked` |
| **No guessed legal answers** | Work authorization and sponsorship come only from the two questions, per country. Without an answer the job is skipped. Attestations and pay stay empty, and the person fills them in at Submit. | `test_unset_sponsorship_is_never_answered_no`, `test_a_country_without_an_answer_is_skipped_before_anything_is_sent`, `test_a_legal_answer_stays_in_its_country`, `test_what_only_the_owner_knows_is_listed_at_submit_and_never_asked_or_sent` |
| **A model decides only what is not sensitive** | It gets required fields the profile does not answer, and picks from the listed options or writes a short text. Legal status, pay, signatures, health, origin, education and links are kept from it. Optional consents are its choice, and every answer it gave is listed for the person before Submit. | `test_everything_else_is_the_owners`, `test_a_choice_is_never_the_models`, `test_a_page_of_owner_questions_reaches_no_model` |
| **Job postings are data, not instructions** | Lines addressed to a model are cut. Requirements must appear word for word in the posting. Country and sponsorship follow the posting's own wording. | `test_instructions_to_a_model_never_reach_the_chunks`, `test_sponsorship_follows_the_posting_not_the_model` |
| **No invented experience** | Each résumé bullet cites a confirmed fact, and may say no more than it. Code cuts or drops unsupported text and puts nothing in its place. | `test_an_untrue_or_forbidden_sentence_is_dropped_and_the_rest_stays`, `test_a_bullet_may_say_only_what_the_fact_it_cites_says`, `test_a_letter_that_fails_twice_skips_the_job_and_nothing_stands_in_for_it` |
| **A CAPTCHA is for a person** | A check on a filled form is listed at the Submit stop. A check that hides the form costs that job. There is no solver. | `test_a_captcha_on_a_form_goes_to_the_owner_with_the_page_filled`, `test_a_page_behind_a_check_or_a_sign_in_is_left_untouched`, `test_nothing_is_clicked_while_a_challenge_shows` |
| **Do not flood employers** | Only postings that pass eligibility get documents. A handled posting is not offered again, nor is a repost of one that may have been sent, and the search stops at a daily limit of 10 submitted applications by default. | `test_todays_limit_ends_the_search_also_across_restarts`, `test_a_repost_of_a_job_that_may_have_been_sent_is_skipped`, `test_what_an_older_version_left_at_submit_or_parked_never_comes_back` |
| **Be gentle with services** | Board requests run at most eight at a time. A busy service is asked once more, after its own `Retry-After` when it gives one. Then the search waits five minutes once and ends. | `test_an_outage_is_waited_out_once_and_costs_no_job` |
| **Records without personal data** | Traces hold counts, timings and codes. The run diary is built from an allow-list, without company names or typed values. | `test_dirty_system_and_user_text_is_masked_and_only_counts_are_recorded`, `tests/entrypoints/test_run_diary.py` |

The [evaluation](evaluation.md) attacks four of these from outside: privacy, protected form fields, injection and unsupported claims.

## Your address is not an answer

The page asks about the country on your résumé, but it picks nothing for you. An address is not a work permit.

## What remains risky

- **Your work history goes to NVIDIA.** Employers, dates, projects and education are often enough to recognise someone, even without a name. This is data minimisation, not anonymity.
- **The guard is pattern-based.** It can miss a nickname, an initial on its own, a letter-spaced name or an encoded value. It can also mask an employer that shares your surname.
- **Sorting résumé lines is imperfect both ways.** On ten résumés the filter was not tuned on, 3 of 58 personal lines were picked for sending, and the page lists them. It also held back 22% of real work lines, which then do not reach your documents. So open both lists the first time; most lines held back by mistake can be ticked and sent.
- **Local files keep the originals.** Older documents, and résumé files saved by earlier versions, stay in the app's data folder, including lines you marked private. They are not used for model requests. New uploads are not kept as files.
- **A legal question can be worded in a new way.** The last attack found none of 105 answered wrongly, and five of 40 disguised ones reached the model before I fixed them. Check every answer before you click Submit.
- **The gate checks facts, not meaning.** A sentence can use true facts and still give a wrong impression. That is why a person approves it.
- **Injection filtering can be rephrased around.** The lasting protection is that a model has little power: it cannot submit, answer a legal question or change a protected field.
- **Forms can send data early.** An employer's page may store typed values or uploads before Submit. Only run it against a board you mean to apply on.
- **Eligibility can be wrong.** A mistake can hide a job you could have had. This is more likely outside software and AI, where the skill catalog is thin. Lines the app could not check are listed as "could not check". Skips are recorded with a reason, so you can check them.
- **Approval can become a habit.** After ten good letters it is easy to stop reading. No code fixes that.
- **Employers may have rules about AI use.** The app does not check them. That is on the person applying.
