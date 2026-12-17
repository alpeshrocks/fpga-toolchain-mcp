`timescale 1ns / 1ps
module hidden_tb;
    reg  signed [7:0] a, b;
    wire signed [7:0] max;
    integer           errors = 0;
    integer           i, k;
    integer           expected;

    signed_max dut (.a(a), .b(b), .max(max));

    initial begin
        for (i = -128; i < 128; i = i + 13) begin
            for (k = -128; k < 128; k = k + 11) begin
                a = i[7:0];
                b = k[7:0];
                #1;
                expected = (i > k) ? i : k;
                if ($signed(max) !== expected) begin
                    $display("FAIL: max(%0d, %0d) = %0d, expected %0d at t=%0t", i, k, $signed(max), expected, $time);
                    errors = errors + 1;
                end
            end
        end
        if (errors == 0) $display("PASS: signed_max");
        $finish;
    end
endmodule
